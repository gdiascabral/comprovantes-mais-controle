# -*- coding: utf-8 -*-
"""Continuar de onde parou (04/12/2026): a busca que cai nos saldos não joga
fora os pagamentos já lidos. Sem Tk: a tela nasce por __new__. Fictício."""
import datetime as dt
import queue
import threading
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

pytest.importorskip("playwright")

from conciliacao.errors import ErpError  # noqa: E402
from conciliacao.models import ErpAccount, Periodo  # noqa: E402
from pagamentos_dia.leitura_do_dia import LeituraDosPagamentos  # noqa: E402
from tela_do_dia import decisoes as dc  # noqa: E402
from tela_do_dia import erp_do_dia  # noqa: E402
from tela_do_dia import frame as m  # noqa: E402
from tela_do_dia import saldos as sd  # noqa: E402

PERIODO = Periodo(dt.date(2026, 11, 5), dt.date(2026, 12, 4))
DE_HOJE = Periodo(dt.date.today(), dt.date.today())
DE_ONTEM = Periodo(dt.date.today() - dt.timedelta(days=1), dt.date.today() - dt.timedelta(days=1))
PRONTA = dt.datetime(2026, 12, 4, 14, 38)


def _guardada(periodo=PERIODO, pronta=PRONTA, leitura="lida"):
    return dc.LeituraGuardada(periodo, leitura, pronta)


# ------------------------------------------------------------- quando serve
def test_serve_no_mesmo_periodo_ate_a_validade():
    g = _guardada()
    assert dc.guardada_que_serve(g, PERIODO, PRONTA + dt.timedelta(minutes=30)) is g


@pytest.mark.parametrize("periodo, agora", [
    (Periodo(dt.date(2026, 11, 6), dt.date(2026, 12, 4)), PRONTA),
    (PERIODO, PRONTA + dt.timedelta(minutes=31)),
    (PERIODO, PRONTA - dt.timedelta(minutes=1)),             # relógio voltou
])
def test_nao_serve_outro_periodo_nem_velha(periodo, agora):
    assert dc.guardada_que_serve(_guardada(), periodo, agora) is None


def test_nao_serve_de_um_dia_para_o_outro():
    g = _guardada(pronta=dt.datetime(2026, 12, 4, 23, 50))
    assert dc.guardada_que_serve(g, PERIODO, dt.datetime(2026, 12, 5, 0, 5)) is None
    assert dc.guardada_que_serve(None, PERIODO, PRONTA) is None


# ------------------------------------------------------------------- a tela
class _Api:
    def __init__(self): self.capturou = 0

    def capturar_credenciais(self, log):
        self.capturou += 1
        return True


@pytest.fixture
def tela(monkeypatch, tmp_path):
    t = m.TelaDoDiaFrame.__new__(m.TelaDoDiaFrame)
    t.q, t._parar, t._guardada = queue.Queue(), threading.Event(), None
    t.api = _Api()
    t.anx = SimpleNamespace(garantir_sessao=lambda log: t.api)
    t._cliente_nuvem = t._registro_nuvem = lambda: None
    t.lidas, t.saldo = [], []              # leituras longas feitas; respostas dos saldos

    def ler_pagamentos(*_a, **_k):
        leitura = LeituraDosPagamentos(periodo=(), lancamentos=[object()])
        t.lidas.append(leitura)
        return leitura

    def ler_saldos(*_a, **_k):
        resposta = t.saldo.pop(0)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    monkeypatch.setattr(m.util, "pasta_base", lambda: tmp_path)
    monkeypatch.setattr(m, "load_config", lambda p: SimpleNamespace(caminhos={}))
    monkeypatch.setattr(m.AccountMapping, "load", lambda p: None)
    monkeypatch.setattr(m.leitura_do_dia, "ler_pagamentos", ler_pagamentos)
    monkeypatch.setattr(m.reembolso, "carregar", lambda b: None)
    monkeypatch.setattr(m.regras_pag, "carregar_fornecedores", lambda: {})
    monkeypatch.setattr(m.regras_pag, "carregar_confirmar", lambda: ())
    monkeypatch.setattr(m.ia_do_dia, "da_maquina", lambda log: None)
    monkeypatch.setattr(m.erp_do_dia, "ler_saldos", ler_saldos)
    monkeypatch.setattr(m.nuvem_do_dia, "ler", lambda *a, **k: "nuvem")
    monkeypatch.setattr(m, "tem_banco_lido", lambda raiz, data: t.banco_lido)
    t.banco_lido = False
    monkeypatch.setattr(m, "ler_regras", lambda p: "regras")
    monkeypatch.setattr(m.widgets, "registrar_atividade", lambda *a, **k: None)
    tentar = dc.tentar_de_novo
    monkeypatch.setattr(m.dc, "tentar_de_novo",
                        lambda acao, **k: tentar(acao, dormir=lambda s: None, **k))
    return t


def _mensagens(t):
    saida = []
    while not t.q.empty():
        saida.append(t.q.get())
    return saida


def _entregue(mensagens):
    return [v for tipo, v in mensagens if tipo == "leitura"]


def _registro(mensagens):
    return "\n".join(str(v) for tipo, v in mensagens if tipo == "log")


def test_saldo_que_cai_guarda_e_a_proxima_busca_nao_le_os_pagamentos(tela):
    tela.saldo = [ErpError("aba não abriu"), ErpError("browser has been closed"), [CONTA]]
    tela._t_ler(PERIODO)
    msgs = _mensagens(tela)
    assert not _entregue(msgs) and len(tela.lidas) == 1
    assert tela._guardada.leitura is tela.lidas[0]
    assert "ficaram guardados" in _registro(msgs)

    tela._t_ler(PERIODO, False, tela._guardada)
    (pacote,) = _entregue(_mensagens(tela))
    assert len(tela.lidas) == 1                          # os 13 minutos não se repetem
    assert pacote[2].lancamentos is tela.lidas[0].lancamentos and pacote[3] == [CONTA]
    assert "Reler só os lançamentos" in pacote[2].avisos[0] and len(pacote[2].avisos) == 1
    assert pacote[2].lida_as                             # a hora vai à vista na tela
    assert tela.api.capturou == 1                        # a nuvem usa a api nova
    assert tela._guardada is None


def test_continuar_que_cai_de_novo_segue_guardada_e_com_um_aviso_so(tela, monkeypatch):
    tela.saldo = [ErpError("x")] * 4 + [[CONTA], [CONTA]]
    tela._t_ler(PERIODO)
    primeira = tela._guardada
    tela._t_ler(PERIODO, False, primeira)
    assert tela._guardada is primeira                    # a idade conta da 1ª leitura
    with monkeypatch.context() as mp:                    # cai depois dos saldos
        mp.setattr(m, "ler_regras", lambda p: 1 / 0)
        tela._t_ler(PERIODO, False, primeira)
    assert tela._guardada is primeira
    _mensagens(tela)
    tela._t_ler(PERIODO, True, primeira)                 # pelo "Reler só os lançamentos"
    (pacote,) = _entregue(_mensagens(tela))
    assert pacote[-1] is True and len(pacote[2].avisos) == 1 and len(tela.lidas) == 1


# ------------------------------------- sem o ERP, com a prova de saldos de hoje
CONTA = ErpAccount(id="uuid-alfa", name="ALFA LTDA - BANCO", bank_code="756",
                   agency="0001", account_number="12.345-6", balance=Decimal("10.00"))


def test_com_as_contas_de_hoje_o_saldo_que_cai_nao_para_o_dia(tela, tmp_path):
    erp_do_dia.guardar_contas([CONTA], tmp_path, dt.date.today())
    tela.banco_lido = True
    tela.saldo = [ErpError("aba não abriu")]                 # uma tentativa só
    tela._t_ler(DE_HOJE)
    msgs = _mensagens(tela)
    (pacote,) = _entregue(msgs)
    (conta,) = pacote[3]
    assert conta.balance is None and conta.account_number == "12.345-6"
    assert pacote[2].avisos == [dc.AVISO_SEM_SISTEMA]
    assert "1 minuto" not in _registro(msgs)
    # Os pagamentos ficam: o próximo Buscar pede só os saldos, sem juntar avisos.
    assert tela._guardada.leitura.avisos == []
    tela.saldo = [[CONTA]]
    tela._t_ler(DE_HOJE, False, tela._guardada)
    (pacote,) = _entregue(_mensagens(tela))
    assert pacote[3] == [CONTA] and len(pacote[2].avisos) == 1 and len(tela.lidas) == 1
    assert tela._guardada is None


@pytest.mark.parametrize("banco, periodo, releitura", [
    (False, DE_HOJE, False),                 # nenhum banco lido hoje
    (True, DE_ONTEM, False),                 # dia de trabalho que não é hoje
    (True, DE_HOJE, True),                   # a tela de antes vale mais
])
def test_sem_prova_outro_dia_ou_releitura_nao_abre_sem_o_sistema(
        tela, tmp_path, banco, periodo, releitura):
    erp_do_dia.guardar_contas([CONTA], tmp_path, dt.date.today())
    tela.banco_lido = banco
    tela.saldo = [ErpError("aba não abriu")] * 2             # insiste como antes
    tela._t_ler(periodo, releitura)
    assert not _entregue(_mensagens(tela)) and tela.saldo == []
    assert tela._guardada is not None


def test_pergunta_aberta_alem_da_validade_le_tudo(tela, monkeypatch):
    tela._guardada = _guardada(pronta=dt.datetime.now() - dt.timedelta(minutes=29))

    def responde_tarde(*_a, **_k):
        tela._guardada = None
        monkeypatch.setattr(m.dc, "VALIDADE_DA_GUARDADA_MIN", 10)
        return True
    monkeypatch.setattr(m.messagebox, "askyesno", responde_tarde)
    assert tela._perguntar_se_continua(PERIODO) is None and tela._guardada is None


def test_tem_banco_lido_olha_os_arquivos_do_dia(tmp_path):
    from tela_do_dia import autenticar_inter as ai
    from tela_do_dia import saldos_para_o_dia as spd
    hoje = dt.date(2026, 12, 4)
    assert not spd.tem_banco_lido(tmp_path, hoje)
    lido = SimpleNamespace(saldo=Decimal("1.00"), lido_em=dt.datetime(2026, 12, 4, 13, 48),
                           imagem=None, via="prova de saldos")
    ai.gravar_saldos({"alfa": lido}, ai.caminho_dos_saldos(tmp_path, hoje), hoje, {"alfa": "1"})
    assert spd.tem_banco_lido(tmp_path, hoje)
    assert not spd.tem_banco_lido(tmp_path, hoje + dt.timedelta(days=1))


def test_parar_nos_saldos_para_mesmo_com_as_contas_de_hoje(tela, tmp_path):
    erp_do_dia.guardar_contas([CONTA], tmp_path, dt.date.today())
    tela.banco_lido = True
    tela.saldo = [ErpError("aba não abriu")]
    tela._parar.set()
    tela._t_ler(DE_HOJE)
    assert not _entregue(_mensagens(tela)) and tela._guardada is not None


def test_contas_guardadas_so_valem_no_dia_e_nunca_trazem_saldo(tmp_path):
    hoje = dt.date(2026, 12, 4)
    assert erp_do_dia.contas_de_hoje(tmp_path, hoje) == []
    erp_do_dia.guardar_contas([CONTA], tmp_path, hoje)
    assert erp_do_dia.contas_de_hoje(tmp_path, hoje) == [replace(CONTA, balance=None)]
    assert erp_do_dia.contas_de_hoje(tmp_path, hoje + dt.timedelta(days=1)) == []
    arquivo = tmp_path / erp_do_dia.ARQ_CONTAS_DO_DIA
    assert "10.00" not in arquivo.read_text(encoding="utf-8")
    for lixo in ("{", "[]", '{"data": "2026-12-04"}',
                 '{"data": "2026-12-04", "contas": [{"id": "x"}]}'):
        arquivo.write_text(lixo, encoding="utf-8")
        assert erp_do_dia.contas_de_hoje(tmp_path, hoje) == []


def test_o_saldo_do_dia_sai_do_banco_quando_o_sistema_nao_veio():
    so_banco = sd.LinhaSaldo(1, "ALFA", None, banco=Decimal("50.00"))
    nenhum = sd.LinhaSaldo(2, "BETA", None)
    assert so_banco.saldo_do_dia == Decimal("50.00") and nenhum.saldo_do_dia is None


def test_busca_que_da_certo_nao_guarda_nem_avisa(tela):
    tela.saldo = [[CONTA]]
    tela._t_ler(PERIODO)
    (pacote,) = _entregue(_mensagens(tela))
    assert pacote[2].avisos == [] and tela._guardada is None


def test_leitura_interrompida_nunca_e_guardada(tela, monkeypatch):
    monkeypatch.setattr(m.leitura_do_dia, "ler_pagamentos",
                        lambda *a, **k: SimpleNamespace(interrompida=True))
    tela._t_ler(PERIODO)
    assert tela._guardada is None and not _entregue(_mensagens(tela))


@pytest.mark.parametrize("resposta", [True, False])
def test_pergunta_antes_de_continuar_e_o_nao_joga_fora(tela, monkeypatch, resposta):
    perguntas = []
    monkeypatch.setattr(m.messagebox, "askyesno",
                        lambda t, texto, default: perguntas.append(texto) or resposta)
    g = tela._guardada = _guardada(pronta=dt.datetime.now())
    monkeypatch.setattr(m.dc, "guardada_que_serve", lambda guardada, p, agora, ate=None: guardada)
    assert tela._perguntar_se_continua(PERIODO) is (g if resposta else None)
    assert tela._guardada is (g if resposta else None) and len(perguntas) == 1


def test_sem_guardada_que_sirva_nao_pergunta_nada(tela, monkeypatch):
    monkeypatch.setattr(m.messagebox, "askyesno", lambda *a, **k: pytest.fail("perguntou"))
    assert tela._perguntar_se_continua(PERIODO) is None
    tela._guardada = _guardada(pronta=dt.datetime.now() - dt.timedelta(days=1))
    assert tela._perguntar_se_continua(PERIODO) is None and tela._guardada is None
