# -*- coding: utf-8 -*-
"""Os movimentos do dia no HTML dos pagamentos (item A, 22/10/2026).

Desde 03/12/2026 o movimento com conta certa vira pagamento ou pedido
(`test_html_aportes_na_conta.py`); aqui fica o que sobra INFORMATIVO: de →
para, tipo e valor, sem chave, sem "Copiar", fora do total e da remessa.
Tudo fictício (o repositório é público)."""
from decimal import Decimal

from pagamentos_dia import html_pagamentos as hp
from pagamentos_dia import modelos_html
from tests.test_html_pagamentos import _gravar, _json, _ler

MOVS = [
    {"de": "de fora (sócio ou investidor)", "para": "CONTA ALFA - SICOOB",
     "tipo": "Aporte que entra na mãe", "valor": Decimal("400.00")},
    {"de": "CONTA ALFA - SICOOB", "para": "CONTA BETA - INTER",
     "tipo": "Transferência entre contas", "valor": Decimal("0.10")},
    {"de": "CONTA ALFA - SICOOB", "para": "SOCIO FICTICIO",
     "tipo": "Distribuição de lucros", "valor": Decimal("0.20")},
]


def test_movimentos_do_html_so_tem_de_para_tipo_e_valor():
    linhas = hp.movimentos_do_html(MOVS)
    assert linhas[1] == {"de": "CONTA ALFA - SICOOB", "para": "CONTA BETA - INTER",
                         "tipo": "Transferência entre contas", "valor": "0,10",
                         "centavos": 10}
    for linha in linhas:
        assert set(linha) == {"de", "para", "tipo", "valor", "centavos"}


def test_movimentos_do_html_ignoram_zero_e_negativo():
    assert hp.movimentos_do_html([dict(MOVS[0], valor=Decimal("0")),
                                  dict(MOVS[0], valor=Decimal("-1"))]) == []


def test_movimento_sem_conta_certa_fica_informado_e_fora_do_total(tmp_path):
    movs = [dict(m, de="CONTA QUE NAO EXISTE") for m in MOVS[1:]]
    sem = _gravar(tmp_path / "sem")
    com = _gravar(tmp_path / "com", movimentos=movs)
    dados = _json(_ler(com.geral), "DATA")
    assert [m["tipo"] for m in dados["movimentos"]] == [m["tipo"] for m in movs]
    assert dados["contas"] == _json(_ler(sem.geral), "DATA")["contas"]
    assert com.total == sem.total and com.linhas == sem.linhas
    assert com.movimentos == 2 and com.total_movimentos == Decimal("0.30")
    assert any("movimentos do dia" in linha and "R$ 0,30" in linha
               for linha in com.registro())


def test_sem_movimentos_a_lista_vem_vazia_e_o_registro_nao_fala_dela(tmp_path):
    g = _gravar(tmp_path)
    assert _json(_ler(g.geral), "DATA")["movimentos"] == []
    assert g.movimentos == 0 and not any("movimentos do dia" in x for x in g.registro())


def test_o_modelo_tem_a_secao_informativa_sem_copiar():
    m = modelos_html.MODELO_GERAL
    assert "Movimentos do dia sem conta certa" in m
    inicio = m.index("function renderMovimentos")
    fim = m.index("\n}\n", inicio)
    corpo = m[inicio:fim]
    assert "DATA.movimentos" in corpo
    assert "copybtn" not in corpo and "copyText" not in corpo
    # a soma da seção é própria; o total geral continua só das contas
    assert "movTotal" in corpo
    assert "renderMovimentos()" in m
