# -*- coding: utf-8 -*-
"""O filtro por vencimento dos três HTMLs de pagar (23/12/2026)."""
import pytest

from pagamentos_dia import html_pf, modelos_html

MODELOS = {"geral": modelos_html.MODELO_GERAL, "pf": modelos_html.MODELO_PF,
           "pf_e_moura": html_pf.MODELO}


@pytest.mark.parametrize("nome", MODELOS)
def test_o_filtro_esta_nos_tres_modelos(nome):
    m = MODELOS[nome]
    assert "FILTRO_" not in m
    assert m.count('id="fdata"') == 1 and m.count("function noPeriodo(") == 1
    assert m.count("fdLigar(") == 2          # a definição e a chamada


def test_o_filtro_nao_e_guardado():
    """Filtro esquecido de ontem esconderia o que falta pagar hoje."""
    assert "localStorage" not in modelos_html.FILTRO_JS


def test_a_lista_das_baixas_nao_olha_o_filtro():
    baixas = html_pf.MODELO.split("function listaBaixas()")[1].split("\n}")[0]
    assert "noPeriodo" not in baixas and "oculto" not in baixas


def test_o_que_sai_da_pessoa_fisica_e_dito_no_registro(monkeypatch):
    from pagamentos_dia import html_pagamentos as h
    monkeypatch.setattr(h.relatorio, "nome_da_conta", lambda i: i["conta"])
    monkeypatch.setattr(h.relatorio, "valor_do_item", lambda i: i["valor"])
    lancs = [{"id": "1", "conta": h.CONTA_PF, "valor": 10.5}, {"id": "2", "conta": "ALFA", "valor": 5},
             {"id": "3", "conta": h.CONTA_PF, "valor": 7}]
    ficam, linha = h.sem_os_segurados(lancs, {"1", "2"})
    assert [i["id"] for i in ficam] == ["3"] and "1 item(ns), R$ 10,50" in linha
    assert h.sem_os_segurados(lancs, {"2"})[1] == ""


def test_modelo_sem_o_ponto_do_filtro_quebra_na_hora():
    with pytest.raises(ValueError, match="FILTRO_CSS"):
        modelos_html.com_filtro("<html></html>")
