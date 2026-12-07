"""Autorização de pagamento em título parcelado (dono, 04/12/2026).

A autorização ("PAGAMENTO AUTORIZADO — autorizado por FULANA") fica anexada
ao TÍTULO, não à parcela. Regra:
- libera a PRIMEIRA parcela a vencer, enquanto nenhuma do título foi paga;
- uma parcela seguinte só com autorização NOVA: enviada depois do pagamento
  da parcela anterior (data do arquivo × `dateOfPayment`).
Caso real: medição em 2 parcelas (a 1ª vencendo, a 2ª um ano depois), nenhuma
paga, só a autorização anexada — saía "Não li". Dados fictícios."""
from datetime import date

from pagamentos_dia import nivel, parcelas
from pagamentos_dia.relatorio import Resultado

CPF_OK = "529.982.247-25"


def _p(i, ordem, venc, pago=False, valor=100.0, pago_em=None):
    return {"id": i, "order": ordem, "plannedDate": venc, "paid": pago,
            "markedAsPaid": False, "plannedValue": valor,
            "pendingValue": 0.0 if pago else valor,
            "sumOfPaidValues": valor if pago else 0.0,
            "dateOfPayment": pago_em}


def _vale(titulo, id_parcela, total=2, data=None, datas=None):
    if datas is None:
        datas = [date(2026, 11, 20), data] if data else []
    return parcelas.autorizacao_vale(titulo, id_parcela, total, datas)


def _dois(pago1=False, pago_em=None):
    return {"installments": [_p("a", 0, "2026-12-04", pago1, pago_em=pago_em),
                             _p("b", 1, "2027-12-25")]}


# ------------------------------------------------- 1ª parcela, nada pago
def test_primeira_parcela_sem_nada_pago_vale():
    assert _vale(_dois(), "a") is True


def test_segunda_parcela_sem_a_primeira_paga_nao_vale():
    assert _vale(_dois(), "b") is False


def test_primeira_pela_data_e_nao_so_pela_ordem():
    """Ordem e vencimento discordando: ninguém sabe qual é a primeira."""
    t = {"installments": [_p("a", 0, "2027-01-10"), _p("b", 1, "2026-12-10")]}
    assert _vale(t, "a") is False and _vale(t, "b") is False


def test_duas_parcelas_no_mesmo_dia_nao_vale():
    t = {"installments": [_p("a", 0, "2026-12-10"), _p("b", 1, "2026-12-10")]}
    assert _vale(t, "a") is False


def test_parcela_seguinte_com_pagamento_parcial_segura_a_primeira():
    t = _dois()
    t["installments"][1].update(sumOfPaidValues=10.0, pendingValue=90.0)
    assert _vale(t, "a") is False


def test_esta_com_pagamento_ou_marcada_nao_vale():
    t = _dois()
    t["installments"][0].update(sumOfPaidValues=10.0, pendingValue=90.0)
    assert _vale(t, "a") is False
    t = _dois()
    t["installments"][0]["markedAsPaid"] = True
    assert _vale(t, "a") is False


def test_lista_incompleta_ou_campo_faltando_segura():
    assert _vale({"installments": [_p("a", 0, "2026-12-04")]}, "a") is False
    assert _vale(None, "a") is False
    for campo in ("paid", "sumOfPaidValues", "plannedDate"):
        t = _dois()
        del t["installments"][0][campo]
        assert _vale(t, "a") is False, campo
        t = _dois()
        del t["installments"][1][campo]
        assert _vale(t, "a") is False, campo


# ------------------------------------- parcela seguinte, autorização nova
def test_seguinte_com_autorizacao_depois_do_pagamento_da_anterior_vale():
    t = _dois(pago1=True, pago_em="2026-12-04")
    assert _vale(t, "b", data=date(2027, 12, 20)) is True


def test_seguinte_com_a_autorizacao_velha_nao_vale():
    """A mesma autorização que pagou a 1ª não paga a 2ª."""
    t = _dois(pago1=True, pago_em="2026-12-04")
    assert _vale(t, "b", data=date(2026, 12, 4)) is False
    assert _vale(t, "b", data=date(2026, 12, 1)) is False


def test_seguinte_sem_data_da_autorizacao_ou_do_pagamento_nao_vale():
    assert _vale(_dois(pago1=True, pago_em="2026-12-04"), "b", data=None) is False
    assert _vale(_dois(pago1=True, pago_em=None), "b", data=date(2027, 1, 1)) is False


def test_seguinte_com_a_anterior_paga_em_parte_nao_vale():
    t = _dois(pago1=True, pago_em="2026-12-04")
    t["installments"][0].update(pendingValue=50.0, sumOfPaidValues=50.0)
    assert _vale(t, "b", data=date(2027, 1, 1)) is False


def test_seguinte_com_a_anterior_so_marcada_ou_paga_a_mais_nao_vale():
    t = _dois(pago1=True, pago_em="2026-12-04")
    t["installments"][0]["markedAsPaid"] = True
    assert _vale(t, "b", data=date(2027, 1, 1)) is False
    t = _dois(pago1=True, pago_em="2026-12-04")
    t["installments"][0]["sumOfPaidValues"] = 200.0       # título inteiro numa parcela
    assert _vale(t, "b", data=date(2027, 1, 1)) is False


def test_do_meio_com_a_ultima_ainda_em_aberto():
    t = {"installments": [_p("a", 0, "2026-10-01", True, pago_em="2026-10-01"),
                          _p("b", 1, "2026-11-01"), _p("c", 2, "2026-12-01")]}
    assert _vale(t, "b", total=3, data=date(2026, 10, 20)) is True
    assert _vale(t, "c", total=3, datas=[date(2026, 9, 1), date(2026, 10, 20), date(2026, 10, 21)]) is False


# --------------------------------------------------------------- anotar
def _anotar(titulo, id_linha, total=2, datas=None):
    sel = [{"id": id_linha, "tradePayableId": "T", "numberOfFinancingInstallments": total}]
    r = {"id": id_linha}
    parcelas.anotar(Resultado({"CONTA EXEMPLO": [r]}, []), sel, {"T": titulo}, {},
                    datas_autorizacao=datas)
    return r["parcela"]


def test_anotar_poe_a_marca_na_parcela():
    assert _anotar(_dois(), "a") == {"numero": 1, "total": 2, "autorizacao_vale": True}
    assert _anotar(_dois(), "b")["autorizacao_vale"] is False
    t = _dois(pago1=True, pago_em="2026-12-04")
    assert _anotar(t, "b", datas={"T": [date(2026, 12, 1), date(2027, 1, 5)]})["autorizacao_vale"] is True
    assert _anotar(t, "b")["autorizacao_vale"] is False


def test_anotar_titulo_nao_lido_nao_vale():
    sel = [{"id": "a", "tradePayableId": "T", "numberOfFinancingInstallments": 2}]
    r = {"id": "a"}
    parcelas.anotar(Resultado({"C": [r]}, []), sel, {}, {})
    assert r["parcela"]["autorizacao_vale"] is False


# ---------------------------------------------------------------- nível
def reg(**k):
    base = {"id": "L1", "tipo": "Pix", "dados": f"PIX CPF: {CPF_OK}", "valor": 100.0,
            "favorecido": "PESSOA MODELO", "status": "APTO (autorizado)",
            "conferencia": "valor ? · fornecedor ?", "total_parcelas": 2,
            "autorizado_por": ["FULANA"], "so_autorizacao": True,
            "pago_pela_autorizacao": True}
    base.update(k)
    return base


def test_parcela_que_a_autorizacao_cobre_pode_pagar():
    n = nivel.nivel_da_linha(reg(parcela={"numero": 1, "total": 2, "autorizacao_vale": True}))
    assert n.nome == nivel.PODE_PAGAR
    assert nivel.rotulo(n) == "PODE PAGAR (autorizado por FULANA)"


def test_parcela_que_a_autorizacao_nao_cobre_continua_segurando():
    n = nivel.nivel_da_linha(reg(parcela={"numero": 2, "total": 2, "autorizacao_vale": False}))
    assert n.nome == nivel.NAO_LI
    assert any("título parcelado" in m for m in n.motivos)


def test_sem_a_leitura_do_titulo_continua_segurando():
    """Remessa/Retorno não lê o título: sem a marca, nada muda."""
    assert nivel.nivel_da_linha(reg()).nome == nivel.NAO_LI
    assert nivel.nivel_da_linha(reg(parcela={"numero": 1, "total": 2})).nome == nivel.NAO_LI


def test_marca_que_nao_e_true_nao_libera():
    for v in ("sim", 1, None):
        n = nivel.nivel_da_linha(reg(parcela={"numero": 1, "total": 2, "autorizacao_vale": v}))
        assert n.nome == nivel.NAO_LI, v


def test_coberta_ainda_respeita_os_outros_alarmes():
    p = {"numero": 1, "total": 2, "autorizacao_vale": True}
    assert nivel.nivel_da_linha(reg(parcela=p), vencido=True).nome == nivel.OLHE
    assert nivel.nivel_da_linha(reg(parcela=p, obs_parcela="só depois da vistoria")).nome == nivel.OLHE
    assert nivel.nivel_da_linha(reg(parcela=p, status="ATENÇÃO — sem dados de pgto")).nome != nivel.PODE_PAGAR
    assert nivel.nivel_da_linha(reg(parcela=p, so_autorizacao=False)).nome != nivel.PODE_PAGAR


# ------------------------------------------------- data da autorização
def test_dia_do_last_modified_em_brasilia():
    from anexar.mc_api import dia_do_last_modified as d
    assert d("Fri, 04 Dec 2026 14:56:40 GMT") == date(2026, 12, 4)
    assert d("Sat, 05 Dec 2026 02:10:00 GMT") == date(2026, 12, 4)     # 23:10 em Brasília
    for ruim in ("", None, "04/12/2026", "Fri, 04 Xyz 2026 14:56:40 GMT",
                 "Fri, 31 Feb 2026 14:56:40 GMT"):
        assert d(ruim) is None, ruim


class _Api:
    def __init__(self, datas):
        self.datas, self.pedidos = datas, []

    def data_do_anexo(self, url):
        self.pedidos.append(url)
        v = self.datas.get(url)
        if isinstance(v, Exception):
            raise v
        return v


AUT1 = {"filename": "PAGAMENTO AUTORIZADO - FULANA", "extension": ".pdf",
        "contentType": "application/pdf", "downloadUrl": "https://x/aut1"}
AUT2 = {**AUT1, "downloadUrl": "https://x/aut2"}
NOTA = {"filename": "NF 1234", "extension": ".pdf", "contentType": "application/pdf",
        "downloadUrl": "https://x/nf"}


def test_datas_so_dos_titulos_com_parcela_paga_e_so_das_autorizacoes():
    from pagamentos_dia import leitura_do_dia as ld
    titulos = {"T1": _dois(pago1=True, pago_em="2026-12-04"), "T2": _dois()}
    anexos = {"T1": [AUT1, AUT2, NOTA], "T2": [AUT1]}
    api = _Api({"https://x/aut1": date(2026, 12, 1), "https://x/aut2": date(2027, 1, 5)})
    assert ld.datas_das_autorizacoes(api, titulos, anexos, {}) == {"T1": [date(2026, 12, 1), date(2027, 1, 5)]}
    assert sorted(api.pedidos) == ["https://x/aut1", "https://x/aut2"]


def test_data_que_nao_se_le_fica_de_fora():
    from pagamentos_dia import leitura_do_dia as ld
    titulos = {"T1": _dois(pago1=True, pago_em="2026-12-04")}
    api = _Api({"https://x/aut1": RuntimeError("caiu"), "https://x/aut2": None})
    assert ld.datas_das_autorizacoes(api, titulos, {"T1": [AUT1, AUT2]}, {},
                                     log=lambda m: None) == {}
    assert ld.datas_das_autorizacoes(object(), titulos, {"T1": [AUT1]}, {}) == {}


def test_remontar_leva_as_datas_ate_a_parcela():
    from pagamentos_dia import confirmacao
    chamadas = []
    orig = parcelas.anotar

    def espia(*a, **k):
        chamadas.append(k.get("datas_autorizacao"))
        return a[0]
    parcelas.anotar = espia
    try:
        e = confirmacao.Entradas(selecionados=[], anexos={}, overviews={}, textos={},
                                 urls_ocr=set(), cadastro_reembolso=None,
                                 regras_fornecedor={}, participantes={}, periodo=(None, None))
        e.parcelas_erp, e.datas_autorizacao = {}, {"T": date(2027, 1, 1)}
        confirmacao.remontar(e)
    finally:
        parcelas.anotar = orig
    assert chamadas == [{"T": date(2027, 1, 1)}]


# ------------------------------------------ revisão de dinheiro, 07/12/2026
def test_seguinte_com_uma_autorizacao_so_nao_vale_mesmo_mais_nova():
    """A folha da 1ª anexada depois de paga, ou a baixa com a data do
    vencimento: um arquivo só nunca libera a 2ª parcela."""
    t = _dois(pago1=True, pago_em="2026-11-30")
    assert _vale(t, "b", datas=[date(2026, 12, 2)]) is False
    assert _vale(t, "b", datas=[date(2026, 11, 28), date(2026, 12, 2)]) is True


def test_seguinte_com_duas_autorizacoes_antigas_nao_vale():
    t = _dois(pago1=True, pago_em="2026-12-04")
    assert _vale(t, "b", datas=[date(2026, 12, 1), date(2026, 12, 4)]) is False


def test_terceira_parcela_pede_tres_autorizacoes():
    t = {"installments": [_p("a", 0, "2026-10-01", True, pago_em="2026-10-01"),
                          _p("b", 1, "2026-11-01", True, pago_em="2026-11-01"),
                          _p("c", 2, "2026-12-01")]}
    assert _vale(t, "c", total=3, datas=[date(2026, 9, 1), date(2026, 11, 20)]) is False
    assert _vale(t, "c", total=3,
                 datas=[date(2026, 9, 1), date(2026, 10, 20), date(2026, 11, 20)]) is True


def test_data_do_pagamento_em_numero_segura():
    """Epoch de meia-noite UTC viraria o dia anterior em Brasília."""
    t = _dois(pago1=True, pago_em=1796256000000)          # 2026-12-03T00:00Z
    assert _vale(t, "b", datas=[date(2026, 11, 1), date(2026, 12, 3)]) is False
    t = _dois(pago1=True, pago_em=0)
    assert _vale(t, "b", datas=[date(2026, 11, 1), date(2026, 12, 3)]) is False


def test_baixa_de_zero_reais_nao_e_sem_pagamento():
    t = _dois()
    t["installments"][0]["paids"] = [{"value": 0.0}]
    assert _vale(t, "a") is False
    t = _dois()
    t["installments"][0]["paids"] = []
    assert _vale(t, "a") is True
