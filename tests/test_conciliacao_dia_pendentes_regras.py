# -*- coding: utf-8 -*-
"""Pares das "Conciliações Pendentes" (linha do banco x título do ERP).
Nomes, números e ids fictícios."""
import copy
import json

import pytest

from conciliacao_dia import pendentes_regras as p

CONTA = "ALFA SPE - SICOOB"
DIA = "2026-12-22"
PIX = "PIX EMITIDO OUTRA IF"
CONV = "DEB.CONV.PREFEITURA"


def ofx(*linhas):
    """(valor, memo, nome[, dia])"""
    corpo = ""
    for i, ln in enumerate(linhas):
        valor, memo, nome = ln[:3]
        dia = (ln[3] if len(ln) > 3 else DIA).replace("-", "")
        corpo += (f"<STMTTRN><TRNTYPE>X</TRNTYPE><DTPOSTED>{dia}</DTPOSTED><TRNAMT>{valor}</TRNAMT>"
                  f"<FITID>F{i}</FITID><MEMO>{memo}</MEMO><NAME>{nome}</NAME></STMTTRN>\n")
    return f"<BANKTRANLIST>{corpo}</BANKTRANLIST>"


def sugestao(parc, valor=95.0, fav="LOJA ZETA", **k):
    m = {"installmentId": parc, "paidId": None, "receiptId": None, "accountExchangeId": None,
         "name": "Placas", "value": valor, "referenceDate": "2026-12-18T00:00:00",
         "plannedDate": f"{DIA}T00:00:00", "documentNumber": None,
         "participant": {"id": "f1", "name": fav}, "category": {"id": "c1", "name": None},
         "nature": None, "work": None, "costCentreType": "WORK", "wireTransfer": False,
         "costCentreDetails": [{"work": {"id": "w1", "name": "RUA 1 QD 2 LT 3"},
                                "task": {"id": None}, "value": valor}],
         "confirmedMatch": False}
    m.update(k)
    return m


def item(valor, memo, *sugestoes, dia=DIA):
    return {"id": None, "transaction": {"fitId": "H", "type": "DEBIT" if valor < 0 else "CREDIT",
                                        "date": f"{dia}T00:00:00", "amount": valor, "memo": memo},
            "possibleMatches": list(sugestoes)}


def lido(valor=95.0, venc=DIA, paids=(), pendente=None, conta=CONTA, cc=("RUA 1 QD 2 LT 3",),
         oc="", desc="Placas"):
    return {"parcela": {"plannedDate": f"{venc}T00:00:00", "plannedValue": valor,
                        "paids": list(paids), "pendingValue": valor if pendente is None else pendente},
            "overview": {"accountName": conta, "costCentres": [{"work": {"name": c}} for c in cc],
                         "purchaseOrder": {"number": oc} if oc else None, "description": desc}}


def rodar(itens, titulos, texto, html=None, incertos=()):
    return p.montar(itens, titulos, p.linhas_do_ofx([texto]), html or {}, CONTA, incertos)


# ------------------------------------------------------------- leituras

def test_a_mesma_linha_em_dois_ofx_conta_uma_vez():
    t = ofx((-95, PIX, "Pix enviado A"), (-95, PIX, "Pix enviado A"))
    assert len(p.linhas_do_ofx([t, t])) == 2


def test_html_da_o_favorecido_e_a_descricao_pelo_id_da_parcela():
    dado = {"contas": [{"nome": "X", "entries": [
        {"id": "p1", "descricao": "RUA 1 QD 2 LT 3 OC 77", "favorecido": "LOJA ZETA"},
        {"id": "p2#8369", "descricao": "D2", "favorecido": "F2"}]}]}
    html = f"<script>\nconst DATA = {json.dumps(dado)};\n</script>"
    lidos = p.descricoes_do_html([html, "outro formato"])
    assert lidos["p1"]["descricao"].endswith("OC 77") and lidos["p2"]["favorecido"] == "F2"


# ------------------------------------------------------------- pares

def test_pix_iguais_com_tantos_titulos_quantas_linhas_viram_pares():
    s = [sugestao("a"), sugestao("b"), sugestao("outra")]
    itens = [item(-95, PIX, *s), item(-95, PIX, *s)]
    tit = {"a": lido(), "b": lido(), "outra": lido(conta="BETA SPE - SICOOB")}
    pares, sobras = rodar(itens, tit, ofx((-95, PIX, "Pix enviado Loja Zeta"),
                                          (-95, PIX, "Pix enviado Loja Zeta")))
    assert sorted(x.parcela for x in pares) == ["a", "b"] and sobras == []
    assert all(x.certo for x in pares)


def test_sobrando_titulo_igual_nao_escolhe():
    s = [sugestao("a"), sugestao("b")]
    pares, sobras = rodar([item(-95, PIX, *s)], {"a": lido(), "b": lido()},
                          ofx((-95, PIX, "Pix enviado Loja Zeta")))
    assert pares == [] and "2 títulos" in sobras[0].motivo


def test_html_desempata_mas_nasce_desmarcado():
    s = [sugestao("a"), sugestao("b")]
    pares, sobras = rodar([item(-95, PIX, *s)], {"a": lido(), "b": lido()},
                          ofx((-95, PIX, "Pix enviado Loja Zeta")),
                          {"b": {"descricao": "RUA 1 QD 2 LT 3 OC 5", "favorecido": "LOJA ZETA"}})
    assert [x.parcela for x in pares] == ["b"] and pares[0].certo is False and sobras == []


def test_um_titulo_para_duas_linhas_iguais_nao_escolhe():
    s = [sugestao("a")]
    pares, sobras = rodar([item(-95, PIX, *s)] * 2, {"a": lido()},
                          ofx((-95, PIX, "Pix enviado Loja Zeta"), (-95, PIX, "Pix enviado Loja Zeta")))
    assert pares == [] and len(sobras) == 2


@pytest.mark.parametrize("muda, trecho", [
    (dict(venc="2026-12-23"), "vence em 23/12/2026"),
    (dict(conta="BETA SPE - SICOOB"), "outra conta"),
    (dict(paids=[{"id": "x"}], pendente=0), "já tem baixa"),
    (dict(pendente=40.0), "já tem baixa"),
    (dict(cc=("A", "B")), "centro de custo"),
])
def test_travas_do_titulo(muda, trecho):
    pares, sobras = rodar([item(-95, PIX, sugestao("a"))], {"a": lido(**muda)},
                          ofx((-95, PIX, "Pix enviado Loja Zeta")))
    assert pares == [] and trecho in sobras[0].motivo


def test_titulo_que_nao_deu_para_ler_nega():
    for ruim in ({}, {"parcela": {}, "overview": {}}, {"parcela": None, "overview": None}):
        pares, sobras = rodar([item(-95, PIX, sugestao("a"))], {"a": ruim},
                              ofx((-95, PIX, "Pix enviado Loja Zeta")))
        assert pares == [] and "não consegui ler" in sobras[0].motivo


def test_titulo_com_envio_sem_resposta_nao_volta():
    pares, sobras = rodar([item(-95, PIX, sugestao("a"))], {"a": lido()},
                          ofx((-95, PIX, "Pix enviado Loja Zeta")), incertos={"a"})
    assert pares == [] and "sem confirmação" in sobras[0].motivo


def test_quem_recebeu_diferente_nao_casa():
    pares, sobras = rodar([item(-95, PIX, sugestao("a"))], {"a": lido()},
                          ofx((-95, PIX, "Pix enviado Beltrano Qualquer")))
    assert pares == [] and "quem recebeu" in sobras[0].motivo


def test_reembolso_casa_pelo_nome_que_esta_no_html():
    pares, _ = rodar([item(-95, PIX, sugestao("a"))], {"a": lido()},
                     ofx((-95, PIX, "Pix enviado Zoraide Quintela")),
                     {"a": {"descricao": "x", "favorecido": "ZORAIDE QUINTELA (reembolso de LOJA ZETA)"}})
    assert [x.parcela for x in pares] == ["a"]


def test_convenio_casa_pela_descricao_cortada_em_32():
    s = [sugestao("alv", fav="PREF", documentNumber="1234501"),
         sugestao("uso", fav="PREF", documentNumber="1234502")]
    tit = {"alv": lido(desc="Alvará", cc=("RUA 1 QD 22 LT 33",)),
           "uso": lido(desc="Uso do Solo", cc=("RUA 1 QD 22 LT 33",))}
    itens = [item(-95, CONV, *s), item(-95, CONV, *s)]
    texto = ofx((-95, CONV, "RUA 1 QD 22 LT 33 ALVARA 1234501"), (-95, CONV, "RUA 1 QD 22 LT 33 USO DO SOLO 12"))
    pares, sobras = rodar(itens, tit, texto)
    assert {x.parcela: x.banco for x in pares} == {
        "alv": "RUA 1 QD 22 LT 33 ALVARA 1234501", "uso": "RUA 1 QD 22 LT 33 USO DO SOLO 12"}
    assert sobras == []


def test_descricao_de_outro_lote_nao_casa():
    pares, _ = rodar([item(-95, CONV, sugestao("a", documentNumber="1234501"))],
                     {"a": lido(desc="Alvará", cc=("RUA 1 QD 22 LT 3",))},
                     ofx((-95, CONV, "RUA 1 QD 22 LT 33 ALVARA 1234501")))
    assert pares == []


@pytest.mark.parametrize("texto, casa", [
    ("RUA 1 QD 2 LT 3 C 45 M 6", True), ("RUA 1 QD 2 LT 3 C 45 M 7", False),
    ("RUA 1 QD 2 LT 3 C 6 M 45", False), ("RUA 1 QD 2 LT 3 OC 45", False)])
def test_mestre_de_obra_confere_contrato_e_medicao(texto, casa):
    pares, _ = rodar([item(-95, "TED", sugestao("a", fav="Fulano"))],
                     {"a": lido(desc="Mão de obra - 45 - Medição: 6")}, ofx((-95, "TED", texto)))
    assert bool(pares) is casa


def test_linha_ja_conciliada_no_ofx_nao_atrapalha_quem_tem_descricao():
    s = [sugestao("b", documentNumber="1234502")]
    pares, _ = rodar([item(-95, CONV, *s)], {"b": lido(desc="Alvará")},
                     ofx((-95, CONV, "RUA 1 QD 2 LT 3 ALVARA 1234501"),
                         (-95, CONV, "RUA 1 QD 2 LT 3 ALVARA 1234502")))
    assert [x.parcela for x in pares] == ["b"]


def test_pendente_de_outra_pessoa_nao_leva_o_titulo_de_quem_ja_saiu():
    """OFX com duas linhas iguais no ERP (A e B), uma já conciliada: não se
    sabe qual ficou, então não se concilia."""
    pares, sobras = rodar([item(-95, PIX, sugestao("a"))], {"a": lido()},
                          ofx((-95, PIX, "Pix enviado Loja Zeta"),
                              (-95, PIX, "Pix enviado Beltrano Qualquer")))
    assert pares == [] and sobras


def test_linha_que_nao_esta_no_ofx_fica_de_fora():
    pares, sobras = rodar([item(-95, PIX, sugestao("a"))], {"a": lido()}, ofx())
    assert pares == [] and "OFX" in sobras[0].motivo


def test_entrada_e_linha_sem_sugestao_vao_para_as_sobras():
    pares, sobras = rodar([item(500, "PIX RECEBIDO", sugestao("a", 500)), item(-7, "TARIFA")], {},
                          ofx((500, "PIX RECEBIDO", "X"), (-7, "TARIFA", "")))
    assert pares == [] and len(sobras) == 2
    assert "entrada" in sobras[0].motivo and "não sugere" in sobras[1].motivo


def test_o_mesmo_titulo_nunca_em_dois_pares():
    """Sugerido para duas linhas de histórico diferente."""
    s = sugestao("a")
    pares, sobras = rodar([item(-95, PIX, s), item(-95, "PIX MESMA IF", s)], {"a": lido()},
                          ofx((-95, PIX, "Pix enviado Loja Zeta"),
                              (-95, "PIX MESMA IF", "Pix enviado Loja Zeta")))
    assert pares == [] and len(sobras) == 2


# ------------------------------------------------------------- o pedido

def test_pedido_igual_ao_da_tela():
    it = item(-95, PIX, sugestao("a", documentNumber="N1"), sugestao("b"))
    antes = copy.deepcopy(it)
    corpo = p.corpo_do_pedido(it, "a", ou="OU", conta_id="C", usuario="U")
    assert it == antes
    assert (corpo["ouId"], corpo["accountId"], corpo["authenticatedUserId"]) == ("OU", "C", "U")
    dto = corpo["transactionDTO"]
    assert [m["confirmedMatch"] for m in dto["possibleMatches"]] == [True, False]
    assert dto["multipleConfiguredMatches"] == []
    assert dto["configuredMatch"] == {
        "value": -95, "referenceDate": "2026-12-18T00:00:00", "wireTransfer": False,
        "name": "Placas", "documentNumber": "N1", "participant": {"id": "f1", "name": "LOJA ZETA"},
        "category": {"id": "c1", "name": None}, "costCentreType": "WORK",
        "costCentreDetails": [{"work": {"id": "w1", "name": "RUA 1 QD 2 LT 3"}, "value": 95.0}]}


@pytest.mark.parametrize("muda", [dict(nature={"id": "n"}), dict(work={"id": "w"}),
                                  dict(paidId="x"), dict(accountExchangeId="x"),
                                  dict(wireTransfer=True), dict(costCentreDetails=[])])
def test_formato_nao_provado_e_recusado(muda):
    with pytest.raises(p.FormatoNaoPrevisto):
        p.corpo_do_pedido(item(-95, PIX, sugestao("a", **muda)), "a", ou="O", conta_id="C", usuario="U")


def test_baixa_conferida_so_com_tudo_batendo():
    boa = {"pendingValue": 0, "paids": [{"paidValue": 95.0, "payingDate": f"{DIA}T00:00:00",
           "account": {"id": "C"}, "transactionRegistry": {"origin": "OFX"}}]}
    assert p.baixa_certa(boa, 9500, DIA, "C")
    for muda in ({"paidValue": 94.0}, {"payingDate": "2026-12-23"}, {"account": {"id": "D"}},
                 {"transactionRegistry": None}):
        ruim = copy.deepcopy(boa)
        ruim["paids"][0].update(muda)
        assert not p.baixa_certa(ruim, 9500, DIA, "C")
    assert not p.baixa_certa({"paids": [], "pendingValue": 0}, 9500, DIA, "C")
    assert not p.baixa_certa({**boa, "pendingValue": None}, 9500, DIA, "C")
    assert not p.baixa_certa(None, 9500, DIA, "C")
