# -*- coding: utf-8 -*-
"""O cartão "Conciliar pendentes" montado de verdade (fixture `raiz`). Nenhum
Chrome nem ERP: a vaga do Anexar é um dublê que roda na hora."""
from concurrent.futures import Future
from types import SimpleNamespace as NS

import pytest

from conciliacao_dia import frame as f
from conciliacao_dia import ofx_regras as r
from conciliacao_dia import pendentes_erp as e
from conciliacao_dia import pendentes_na_tela as t
from conciliacao_dia import pendentes_regras as p


class _Anx:
    mc = NS(page=NS(wait_for_timeout=lambda ms: None))

    def __init__(self):
        self.ocupado, self.donas = False, []

    def avisar_se_ocupado(self, quem, aba=None):
        return self.ocupado

    def garantir_sessao(self, log=None):
        return NS(page=NS(wait_for_timeout=lambda ms: None))

    def submeter(self, nome, fn, *a, dona=None, **kw):
        self.donas.append(dona)
        fut = Future()
        fut.set_result(fn(*a, **kw))
        return fut


def _par(parc, certo=True):
    return p.Par("2026-12-22", -9500, "PIX", "Pix enviado Loja Zeta", parc, "LOJA ZETA",
                 "RUA 1 QD 2 LT 3", "", "RUA 1 QD 2 LT 3 OC 5", "quem recebeu", certo)


@pytest.fixture
def aba(raiz, monkeypatch, tmp_path):
    monkeypatch.setattr(f.ConciliacaoDiaFrame, "_pasta_pagamentos", lambda self: tmp_path)
    a = f.ConciliacaoDiaFrame(raiz, _Anx())
    a.pack(fill="both", expand=True)
    a.mapping = object()
    a.contas_ofx = [r.ContaOfx(erp_id=i, nome=f"CONTA {i}", banco=r.SICOOB, numero="1-1",
                               do_dia=True, motivo="") for i in ("A", "B")]
    a._desenhar_lista()
    a._ligar(True)
    monkeypatch.setattr(t.erp, "do_anexar", lambda api, log=None: "acesso")
    monkeypatch.setattr(t.messagebox, "showinfo", lambda *x, **k: None)
    monkeypatch.setattr(t.messagebox, "showwarning", lambda *x, **k: None)
    raiz.update_idletasks()
    yield a
    a.fechar()
    a.destroy()


def _com_pares(aba, *pares, sobras=()):
    aba.pendentes._receber([(aba.contas_ofx[0], list(pares), list(sobras), "")])


def test_antes_da_leitura_do_erp_fica_apagado(aba):
    aba._ligar(False)
    assert str(aba.pendentes.b_ler.cget("state")) == "disabled"
    aba._ligar(True)
    assert str(aba.pendentes.b_ler.cget("state")) == "normal"


def test_le_as_marcadas_e_sem_marca_as_do_ultimo_ofx(aba, monkeypatch):
    lidas = []
    monkeypatch.setattr(t.erp, "ler_conta", lambda ac, i, parar, esperar: lidas.append(i) or ([], {}))
    monkeypatch.setattr(t.erp, "contas_com_ofx", lambda pasta, todas=False: {"B"})
    aba.pendentes.ler()
    aba.pendentes._drain_uma_vez()
    aba._alternar("A")
    aba.pendentes.ler()
    assert lidas == ["B", "A"] and aba.anx.donas == [aba, aba]


def test_conta_que_nao_leu_aparece_com_o_motivo_e_nao_derruba_a_outra(aba, monkeypatch):
    def ler(ac, i, parar, esperar):
        if i == "A":
            raise e.ErpNaoRespondeu("o ERP respondeu 500")
        return [], {}
    monkeypatch.setattr(t.erp, "ler_conta", ler)
    aba.marcadas = {"A", "B"}
    aba.pendentes.ler()
    aba.pendentes._drain_uma_vez()
    textos = [aba.pendentes.t.item(i, "text") for i in aba.pendentes.t.get_children()]
    assert any("500" in x for x in textos) and any("nada pendente" in x for x in textos)


def test_certos_nascem_marcados_e_os_do_html_nao(aba):
    _com_pares(aba, _par("a"), _par("b", certo=False),
               sobras=[p.Sobra("2026-12-22", -500, "TARIFA", "", "o ERP não sugere nenhum título")])
    assert aba.pendentes.marcados == {"a"}
    assert "1 de 2" in aba.pendentes.lbl.cget("text") and "1 sem par" in aba.pendentes.lbl.cget("text")
    aba.pendentes._alternar("b")
    assert aba.pendentes.marcados == {"a", "b"}
    assert str(aba.pendentes.b_conciliar.cget("state")) == "normal"


def test_so_grava_depois_do_sim_e_so_os_marcados(aba, monkeypatch):
    enviados = []

    def conciliar(ac, conta, pares, pasta, **k):
        enviados.append((conta, [x.parcela for x in pares]))
        res = [e.Resultado(x, e.OK) for x in pares]
        for x in res:
            k["avisar"](x)
        return res
    monkeypatch.setattr(t.erp, "conciliar", conciliar)
    _com_pares(aba, _par("a"), _par("b", certo=False))
    perguntas = []
    monkeypatch.setattr(t.messagebox, "askokcancel", lambda tit, x, **k: perguntas.append(x) or False)
    aba.pendentes.conciliar()
    assert enviados == [] and "R$ 95,00" in perguntas[0]
    monkeypatch.setattr(t.messagebox, "askokcancel", lambda *x, **k: True)
    aba.pendentes.conciliar()
    assert enviados == [("A", ["a"])]
    aba.pendentes._drain_uma_vez()
    assert aba.pendentes.marcados == set()            # o conciliado sai da marca
    aba.pendentes._alternar("a")
    assert aba.pendentes.marcados == set()            # e não volta


def test_outra_aba_no_erp_recusa_sem_apagar_os_botoes(aba):
    _com_pares(aba, _par("a"))
    aba.anx.ocupado = True
    aba.pendentes.ler()
    aba.pendentes.conciliar()
    assert aba.anx.donas == [] and str(aba.pendentes.b_conciliar.cget("state")) == "normal"


def test_o_cartao_tem_altura(aba, raiz):
    raiz.update()
    assert aba.c3.winfo_height() > 0


def test_parar_no_meio_mostra_as_contas_que_nao_foram_lidas(aba, monkeypatch):
    def ler(ac, i, parar, esperar):
        aba.pendentes.parar()
        return [], {}
    monkeypatch.setattr(t.erp, "ler_conta", ler)
    aba.marcadas = {"A", "B"}
    aba.pendentes.ler()
    aba.pendentes._drain_uma_vez()
    textos = [aba.pendentes.t.item(i, "text") for i in aba.pendentes.t.get_children()]
    assert len(textos) == 2 and any("não foi lida" in x for x in textos)


def test_incerto_para_todas_as_contas(aba, monkeypatch):
    enviados = []

    def conciliar(ac, conta, pares, pasta, **k):
        enviados.append(conta)
        return [e.Resultado(x, e.INCERTO, "a baixa caiu em OUTRA CONTA") for x in pares]
    monkeypatch.setattr(t.erp, "conciliar", conciliar)
    monkeypatch.setattr(t.messagebox, "askokcancel", lambda *x, **k: True)
    aba.pendentes._receber([(aba.contas_ofx[0], [_par("a")], [], ""),
                            (aba.contas_ofx[1], [_par("b")], [], "")])
    aba.pendentes.conciliar()
    assert enviados == ["A"]


def test_conta_de_nome_repetido_no_erp_nao_e_lida(aba, monkeypatch):
    import dataclasses
    aba.contas_ofx.append(dataclasses.replace(aba.contas_ofx[0], erp_id="Z", nome="conta  a"))
    monkeypatch.setattr(t.erp, "ler_conta", lambda *x: pytest.fail("leu"))
    aba.marcadas = {"A"}
    aba.pendentes.ler()
    aba.pendentes._drain_uma_vez()
    assert "mesmo nome" in aba.pendentes.contas[0][3]


def test_linha_igual_em_conta_nao_lida_segura(aba, monkeypatch):
    monkeypatch.setattr(t.erp, "ler_conta", lambda *x: ([], {}))
    monkeypatch.setattr(t.erp, "contas_com_ofx", lambda pasta, todas=False: {"A", "B"})
    monkeypatch.setattr(t.regras, "montar", lambda *x, **k: ([_par("a")], []))
    igual = p.LinhaOfx("2026-12-22", -9500, "PIX", "Pix enviado Outro")
    monkeypatch.setattr(t.regras, "linhas_do_ofx", lambda textos: [igual])
    monkeypatch.setattr(t.erp, "textos_ofx", lambda pasta, i: [])
    aba.marcadas = {"A"}
    aba.pendentes.ler()
    aba.pendentes._drain_uma_vez()
    assert aba.pendentes.marcados == set() and "CONTA B" in aba.pendentes.contas[0][2][0].motivo
