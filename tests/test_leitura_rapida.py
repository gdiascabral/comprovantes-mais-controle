# -*- coding: utf-8 -*-
"""Leitura só dos em aberto, a prova dela, o andamento e a baixa que para
(23/12/2026). Sem tela; dados fictícios."""
import json
from datetime import date, datetime
from types import SimpleNamespace

from pagamentos_dia import baixa_erp, leitura_do_dia as ld
from pagamentos_dia.pagamentos_frame import falha_da_remessa
from tela_do_dia import decisoes as dc
from tela_do_dia import erp_do_dia
from tela_do_dia import nuvem_do_dia as nd
from tests.test_leitura_do_dia import DIA, ApiFalsa, _lanc, _ler


class ApiDosAbertos(ApiFalsa):
    """Como o ERP: com `so_abertos` não devolve os pagos. `escondidos` são os
    que a rápida perde."""

    def __init__(self, lancamentos, escondidos=(), na_segunda=None, **k):
        super().__init__(lancamentos, **k)
        self.pedidos, self._esc, self._segunda = [], set(escondidos), na_segunda

    def listar_a_pagar(self, ini, fim, log=print, so_abertos=False):
        self.pedidos.append((ini, fim, so_abertos))
        base = self._segunda if self._segunda is not None and len(self.pedidos) > 1 else self._lanc
        return [i for i in base if not so_abertos
                or (not i["paid"] and i["id"] not in self._esc)]


def _ids(leitura):
    return {i["id"] for i in leitura.lancamentos}


def test_sem_prova_a_releitura_e_a_completa_e_o_parcial_prova(tmp_path):
    api = ApiDosAbertos([_lanc("L1"), _lanc("L2", sumOfPaidValues=40.0),
                         _lanc("P", paid=True)])
    leitura = _ler(api, prova_abertos=ld.ProvaDosAbertos(tmp_path))
    assert [p[2] for p in api.pedidos] == [True, False]
    assert _ids(leitura) == {"L1", "L2"} and leitura.so_abertos
    assert not [a for a in leitura.avisos if "FALTAM" in a or "novo" in a]
    assert ld.ProvaDosAbertos(tmp_path).provada
    api.pedidos.clear()
    _ler(api, prova_abertos=ld.ProvaDosAbertos(tmp_path))
    assert [p[2] for p in api.pedidos] == [True, True]


def test_parcial_que_falta_avisa_e_a_proxima_volta_a_completa(tmp_path):
    api = ApiDosAbertos([_lanc("L1"), _lanc("L2", sumOfPaidValues=40.0)], escondidos={"L2"})
    leitura = _ler(api, prova_abertos=ld.ProvaDosAbertos(tmp_path))
    assert any("FALTAM 1" in a for a in leitura.avisos)
    api.pedidos.clear()
    assert _ids(_ler(api, prova_abertos=ld.ProvaDosAbertos(tmp_path))) == {"L1", "L2"}
    assert [p[2] for p in api.pedidos] == [False, False]


def test_sem_parcial_nada_fica_provado_e_arquivo_estragado_nao_vale(tmp_path):
    _ler(ApiDosAbertos([_lanc("L1")]), prova_abertos=ld.ProvaDosAbertos(tmp_path))
    assert not (tmp_path / ld.ProvaDosAbertos.ARQUIVO).exists()
    for ruim in ("{", "[]", json.dumps({"estado": "x"})):
        (tmp_path / ld.ProvaDosAbertos.ARQUIVO).write_text(ruim, encoding="utf-8")
        prova = ld.ProvaDosAbertos(tmp_path)
        assert prova.rapida and not prova.provada


def test_pago_no_meio_da_leitura_sai_da_apuracao():
    antes = [_lanc("L1"), _lanc("L2")]
    depois = [_lanc("L1"), _lanc("L2", paid=True)]
    api = ApiDosAbertos(antes, na_segunda=depois)
    leitura = _ler(api, prova_abertos=ld.ProvaDosAbertos())
    assert _ids(leitura) == {"L1"}
    assert any("pago" in a for a in leitura.avisos)


def test_adiantado_continua_depois_da_releitura_e_pix_futuro_nao_vira_novo():
    boleto = _lanc("L2", plannedDate="2026-10-23", tradePayablePaymentMethod="Boleto")
    pix = _lanc("L3", plannedDate="2026-10-23")
    api = ApiDosAbertos([_lanc("L1"), boleto, pix])
    leitura = _ler(api, adiantar_ate=date(2026, 10, 24), prova_abertos=ld.ProvaDosAbertos())
    assert {p[:2] for p in api.pedidos} == {("2026-10-21", "2026-10-24")}
    assert _ids(leitura) == {"L1", "L2"} and leitura.adiantados == {"L2"}
    assert leitura.adiantar_ate == date(2026, 10, 24)
    assert not [a for a in leitura.avisos if "L3" in a or "novo" in a.lower()]


def test_etapas_saem_na_ordem_anunciada():
    vistas = []
    _ler(ApiFalsa([_lanc("L1")]), na_etapa=vistas.append)
    assert tuple(vistas) == ld.ETAPAS


def test_lista_curta():
    ini, fim = date(2026, 11, 22), date(2026, 12, 21)
    assert "SUSPEITA" in ld.lista_curta(0, ini, fim, True)
    assert "só 2" in ld.lista_curta(2, ini, fim)
    assert ld.lista_curta(5, ini, fim) == "" and ld.lista_curta(0, DIA, DIA) == ""


def test_andamento():
    agora = [100.0]
    a = dc.Andamento(("lista", "anexos"), relogio=lambda: agora[0])
    assert a.texto() == ""
    a.ligar(True)
    a.etapa("anexos")
    a.feito(120, 287)
    agora[0] = 180.0
    assert a.texto() == "Etapa 2 de 2 · anexos · 120 de 287 · 1 min 20 s"
    a.texto_livre("Lendo os saldos...")
    assert a.texto() == ""
    a.etapa("lista")
    a.ligar(False)
    assert a.texto() == ""


def test_guardada_de_outro_ate_nao_serve():
    agora = datetime(2026, 12, 23, 14, 0)
    g = dc.LeituraGuardada("P", SimpleNamespace(adiantar_ate=date(2027, 1, 3)), agora)
    assert dc.guardada_que_serve(g, "P", agora) is None
    assert dc.guardada_que_serve(g, "P", agora, date(2027, 1, 3)) is g


# ------------------------------------------------------------- agendados
def test_agendado_recem_lido_nao_e_relido():
    from tests.test_nuvem_do_dia import ABERTO, HOJE, _Nuvem
    ident = ABERTO["lancamento_id"]

    class Api:
        def listar_a_pagar(self, *_a, **_k):
            raise AssertionError("não era para reler")
    lido = nd.ler(_Nuvem(), DIA, HOJE, api=Api(),
                  recem_lidos=[{"id": ident, "paid": False, "remainingValue": 100.0}])
    assert lido.erro == "" and not [a for a in lido.avisos if "reli" in a]


# ---------------------------------------------------------------- saldos
def test_aba_aberta_vem_antes_da_sessao_central():
    from tests.test_tela_do_dia_erp import CONTAS, SALDOS, ApiDaAba, Cfg, _nao_loga
    api = ApiDaAba({"bank-accounts?": CONTAS, "balances?": SALDOS})
    contas = erp_do_dia.ler_saldos(Cfg(), api, central_ligado=lambda: True, logar=_nao_loga,
                                   log=lambda _s: None, diag=lambda _s: None, aba_primeiro=True)
    assert [c.id for c in contas] == ["uuid-alfa"]


# ----------------------------------------------------------------- baixa
def test_parar_a_baixa_nao_toca_nos_seguintes(monkeypatch):
    feitas = []
    monkeypatch.setattr(baixa_erp, "baixar_uma", lambda _t, li, *_a, **_k: (
        feitas.append(li.seu_numero) or baixa_erp.Resultado(li.seu_numero, li.favorecido, True)))
    linhas = [SimpleNamespace(seu_numero=str(n), favorecido="Modelo") for n in range(3)]
    passos = []
    r = baixa_erp.baixar(None, linhas, DIA, log=lambda _s: None, parar=lambda: len(feitas) >= 1,
                         progresso=lambda n, t: passos.append((n, t)))
    assert feitas == ["0"] and passos == [(1, 3)]
    assert [x.ok for x in r] == [True, False, False] and "não tentado" in r[2].erro


def test_falha_da_remessa_diz_conta_valor_e_motivo():
    texto = falha_da_remessa("Empresa Modelo", [SimpleNamespace(valor=1000.0),
                                                SimpleNamespace(valor=0.5)], "sem número")
    assert "Empresa Modelo: 2 pagamento(s)" in texto and "1.000,50" in texto
    assert texto.endswith("sem número")


# ------------------------------------- revisão de dinheiro de 23/12/2026
def test_prova_nao_vale_com_parcial_nascido_no_meio_nem_com_aberto_faltando():
    prova = ld.ProvaDosAbertos()
    assert prova.comparar([_lanc("L1")], [_lanc("L1", sumOfPaidValues=10.0)]) == []
    assert not prova.provada
    parcial = _lanc("L1", sumOfPaidValues=10.0)
    prova.comparar([parcial], [parcial, _lanc("L2")])
    assert not prova.provada and prova.rapida


class _NuvemComPago:
    def __init__(self, resposta="pago", em_aberto="100.00"):
        self._r, self._foto, self.pedidos = resposta, em_aberto, []

    def agendados_dos_lancamentos(self, ids):
        self.pedidos.append(set(ids))
        return [{"id": 7, "dia": "2026-10-20", "conta": "Alfa", "alvo": "L1",
                 "lancamento_id": "L1", "favorecido": "Modelo", "valor": "100.00",
                 "foto": {"em_aberto": self._foto}}]

    def respostas(self, ids):
        return [{"id": 1, "agendado_id": 7, "resposta": self._r}]


def test_respondido_pago_sem_baixa_nao_volta_a_pagar():
    from tela_do_dia.conferencia import Conferencia
    from tela_do_dia import agendados as ag, geracao
    abertos = [{"id": "L1", "paid": False, "remainingValue": 100.0},
               {"id": "P", "paid": True, "remainingValue": 0.0}]
    nuvem = _NuvemComPago()
    pagos = ag.ler_pagos_sem_baixa(nuvem, abertos)
    assert [a.id for a in pagos] == [7] and nuvem.pedidos == [{"L1"}]
    conf, tirados = geracao.sem_ja_agendados(Conferencia(), [], DIA, pagos)
    assert conf.decisoes["L1"].desmarcado and "dê a baixa" in tirados[0]
    # Agendado de hoje e já respondido "Pago": o dinheiro já saiu.
    assert geracao.sem_ja_agendados(Conferencia(), [], pagos[0].dia, pagos)[1]
    assert not ag.ler_pagos_sem_baixa(_NuvemComPago("nao_saiu"), abertos)


def test_titulo_em_dois_boletos_com_uma_baixa_so_continua_preso():
    from tela_do_dia import agendados as ag
    def agendado(n, valor):
        return ag.Agendado.de_linha({"id": n, "dia": "2026-10-20", "lancamento_id": "L1",
                                     "valor": valor, "foto": {"em_aberto": "1000.00"}})
    def presos(ags, resta):
        respostas = [ag.Resposta(a.id, a.id, "pago") for a in ags]
        return ag.pagos_sem_baixa(ags, respostas, {"L1": {"remainingValue": resta}})
    # Os dois num agendado só (a soma) ou em dois: uma baixa não basta.
    assert presos([agendado(1, "1000")], 500.0)
    assert len(presos([agendado(1, "500"), agendado(2, "500")], 500.0)) == 2
    # Pagou metade e a baixa da metade entrou: o resto é dívida de verdade.
    assert not presos([agendado(1, "500")], 500.0)
    assert presos([agendado(1, "500")], 1000.0)


def test_agendado_depois_do_ate_tambem_segura():
    from datetime import timedelta
    from tela_do_dia import agendados as ag, geracao
    from tela_do_dia.conferencia import Conferencia
    a = ag.Agendado.de_linha({"id": 1, "dia": DIA.isoformat(), "lancamento_id": "L1",
                              "valor": "10"})
    assert geracao.sem_ja_agendados(Conferencia(), [a], DIA - timedelta(days=1))[1]
    assert not geracao.sem_ja_agendados(Conferencia(), [a], DIA)[1]


def test_consulta_dos_agendados_so_leva_id_limpo(monkeypatch):
    from nuvem import pagamentos_do_dia as pdd
    filtros = []
    monkeypatch.setattr(pdd.rest, "ler", lambda _t, _k, filtro="": filtros.append(filtro) or [])
    pdd.DiaNaNuvem("t").agendados_dos_lancamentos(["ab-1", "x),or=(id", "", None])
    assert filtros == ["lancamento_id=in.(ab-1)&order=id.asc"]
