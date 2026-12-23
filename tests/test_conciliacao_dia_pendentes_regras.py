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
    return p.montar(itens, titulos, p.linhas_do_ofx([texto]), html or {}, CONTA, incertos, conta_id="C")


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


# --------------------------------------- achados no replay de 23/12/2026

BOLETO, BOLETO_ERP = "DÉB.TIT.COMPE EFETIVADO", "D\ufffdB.TIT.COMPE EFETIVADO"
NO_HTML = {"a": {"descricao": "RUA 1 QD 2 LT 3 NF 8", "favorecido": "LOJA ZETA"}}


def test_boleto_sem_descricao_no_ofx_com_acento_estragado_vale_pelo_html():
    pares, sobras = rodar([item(-95, BOLETO_ERP, sugestao("a"))], {"a": lido()},
                          ofx((-95, BOLETO, "")), NO_HTML)
    assert [(x.parcela, x.certo) for x in pares] == [("a", True)] and sobras == []


def test_historico_diferente_nao_se_confunde_com_acento_estragado():
    pares, _ = rodar([item(-95, "D\ufffdB.TIT.OUTRO", sugestao("a"))], {"a": lido()},
                     ofx((-95, BOLETO, "")), NO_HTML)
    assert pares == []


def test_boleto_sem_descricao_e_fora_do_html_nao_casa():
    pares, sobras = rodar([item(-95, BOLETO_ERP, sugestao("a"))], {"a": lido()},
                          ofx((-95, BOLETO, "")))
    assert pares == [] and "HTML" in sobras[0].motivo


def test_boleto_sem_descricao_com_titulo_igual_fora_do_html_nasce_desmarcado():
    pares, _ = rodar([item(-95, BOLETO_ERP, sugestao("a"), sugestao("b"))],
                     {"a": lido(), "b": lido()}, ofx((-95, BOLETO, "")), NO_HTML)
    assert [(x.parcela, x.certo) for x in pares] == [("a", False)]


def test_outro_nome_no_banco_com_titulo_unico_no_html_nasce_desmarcado():
    pares, _ = rodar([item(-95, PIX, sugestao("a"))], {"a": lido()},
                     ofx((-95, PIX, "Pix enviado Beltrano Qualquer")), NO_HTML)
    assert [(x.parcela, x.certo) for x in pares] == [("a", False)]
    assert "outro nome" in pares[0].prova


def test_uma_palavra_do_ramo_em_comum_nao_prova_quem_recebeu():
    pares, _ = rodar([item(-95, PIX, sugestao("a", fav="ZETA CALHAS E RUFOS"))], {"a": lido()},
                     ofx((-95, PIX, "Pix enviado Omega das Calhas")))
    assert pares == []


def test_so_a_marca_na_frente_do_nome_pede_conferencia():
    pares, _ = rodar([item(-95, PIX, sugestao("a", fav="ZETALUX"))], {"a": lido()},
                     ofx((-95, PIX, "Pix enviado Zetalux Comunicacao")))
    assert [x.certo for x in pares] == [False]


def test_reembolso_de_prenomes_comuns_casa_pelos_dois_nomes():
    def casa(banco):
        return rodar([item(-95, PIX, sugestao("a", fav="Reembolso Eng JOSE CARLOS"))],
                     {"a": lido()}, ofx((-95, PIX, banco)))[0]
    assert casa("Pix enviado Jose Carlos Quintela") and not casa("Pix enviado Jose Mario Quintela")


def _parcelado(valores=(190.0,), no_titulo=(190.0,), parcelas=2, obra="w1"):
    """A parcela é de 95; o centro de custo vem com o valor do título inteiro."""
    cc = [{"work": {"id": "w1", "name": "RUA 1 QD 2 LT 3"}, "task": {"id": "t1"}, "value": v}
          for v in valores]
    t = lido()
    t["overview"].update(numberOfFinancingInstallments=parcelas, costCentres=[
        {"work": {"id": obra, "name": "RUA 1 QD 2 LT 3"}, "value": v} for v in no_titulo])
    return item(-95, PIX, sugestao("a", costCentreDetails=cc)), t


def _pedido(it, t):
    return p.corpo_do_pedido(it, "a", ou="O", conta_id="C", usuario="U", titulo=t)


@pytest.mark.parametrize("valores, no_titulo", [
    ((190.0,), (190.0,)),               # uma obra
    ((190.0, 190.0), (190.0,)),         # o ERP repete a linha uma vez por parcela
    ((142.5, 142.5), (142.5, 142.5))])  # rateio de verdade em 3x
def test_parcelado_vai_com_o_centro_de_custo_como_o_erp_mandou(valores, no_titulo):
    it, t = _parcelado(valores, no_titulo)
    pares, sobras = rodar([it], {"a": t}, ofx((-95, PIX, ZETA)))
    assert [(x.parcela, x.certo) for x in pares] == [("a", True)] and sobras == []
    cm = _pedido(it, t)["transactionDTO"]["configuredMatch"]
    assert cm["value"] == -95 and [c["value"] for c in cm["costCentreDetails"]] == list(valores)


@pytest.mark.parametrize("muda", [
    dict(parcelas=1), dict(parcelas=None), dict(parcelas="2"), dict(no_titulo=(200.0,)),
    dict(no_titulo=(None,)), dict(no_titulo=()), dict(obra="outra"), dict(obra=None),
    dict(valores=(50.0,), no_titulo=(50.0,))])
def test_rateio_que_nao_e_o_do_titulo_parcelado_fica_de_fora(muda):
    it, t = _parcelado(**muda)
    pares, sobras = rodar([it], {"a": t}, ofx((-95, PIX, ZETA)))
    assert pares == [] and len(sobras) == 1
    with pytest.raises(p.FormatoNaoPrevisto):
        _pedido(it, t)


@pytest.mark.parametrize("no_html, esperado", [(True, [("a", False)]), (False, [])])
def test_boleto_de_parcelado_com_a_irma_de_outro_vencimento_so_pelo_html(no_html, esperado):
    """As duas parcelas têm a mesma OC e o mesmo valor; a do dia nasce desmarcada."""
    texto = "RUA 1 QD 2 LT 3 OC 77"
    a, b = lido(oc="77"), lido(oc="77", venc="2027-01-22")
    html = {"a": {"descricao": texto, "favorecido": "LOJA ZETA", "conta": CONTA}} if no_html else {}
    memo = "DEB.CONV.PAGAMENTO"
    pares, sobras = rodar([item(-95, memo, sugestao("a"), sugestao("b"))], {"a": a, "b": b},
                          ofx((-95, memo, texto)), html)
    assert [(x.parcela, x.certo) for x in pares] == esperado and len(sobras) == 1 - len(esperado)


def test_sugestao_com_linha_do_rateio_faltando_fica_de_fora():
    for valores, no_titulo in (((142.5,), (142.5, 142.5)), ((190.0,) * 3, (190.0,))):
        it, t = _parcelado(valores, no_titulo)
        assert rodar([it], {"a": t}, ofx((-95, PIX, ZETA)))[0] == []


def test_o_rateio_dobrado_depois_da_baixa_nao_passa_por_igual():
    _, antes = _parcelado()
    _, dobrado = _parcelado(no_titulo=(190.0, 190.0))
    assert p.mesmo_rateio(antes, antes) and not p.mesmo_rateio(antes, dobrado)
    assert not p.mesmo_rateio(antes, {})


def test_as_duas_parcelas_no_html_nao_se_escolhe():
    texto, memo = "RUA 1 QD 2 LT 3 OC 77", "DEB.CONV.PAGAMENTO"
    um = {"descricao": texto, "favorecido": "LOJA ZETA", "conta": CONTA}
    pares, sobras = rodar([item(-95, memo, sugestao("a"), sugestao("b"))],
                          {"a": lido(oc="77"), "b": lido(oc="77", venc="2026-12-15")},
                          ofx((-95, memo, texto)), {"a": um, "b": um})
    assert pares == [] and "outro título igual" in sobras[0].motivo


def test_a_irma_nao_afrouxa_a_linha_igual_ja_conciliada():
    texto, memo = "RUA 1 QD 2 LT 3 OC 77 PLACAS XYZW", "DEB.CONV.PAGAMENTO"
    corte = texto[:p.CORTE_DO_NAME]
    html = {"a": {"descricao": texto, "favorecido": "LOJA ZETA", "conta": CONTA}}
    pares, _ = rodar([item(-95, memo, sugestao("a"), sugestao("b"))],
                     {"a": lido(oc="77", desc="PLACAS XYZW"),
                      "b": lido(oc="77", desc="PLACAS XYZW", venc="2027-01-22")},
                     ofx((-95, memo, corte), (-95, memo, "OUTRA COISA")), html)
    assert pares == []


def test_parcelado_sem_o_titulo_lido_nao_vai():
    it, _ = _parcelado()
    with pytest.raises(p.FormatoNaoPrevisto):
        p.corpo_do_pedido(it, "a", ou="O", conta_id="C", usuario="U")


# --------------------------------------- revisão de dinheiro de 23/12/2026

ZETA = "Pix enviado Loja Zeta"


def _pago(origem, conta="C", dia=DIA):
    return [{"paidValue": 95.0, "account": {"id": conta}, "payingDate": f"{dia}T00:00:00",
             "transactionRegistry": {"origin": origem} if origem else None}]


def test_gemeo_com_baixa_a_mao_impede_o_par():
    t = {"a": lido(paids=_pago(None), pendente=0), "b": lido()}
    pares, sobras = rodar([item(-95, PIX, sugestao("a"), sugestao("b"))], t, ofx((-95, PIX, ZETA)))
    assert pares == [] and "outro título igual" in sobras[0].motivo


def test_gemeo_que_ja_gastou_a_linha_dele_no_ofx_nao_impede():
    t = {"a": lido(paids=_pago("OFX"), pendente=0), "b": lido()}
    pares, _ = rodar([item(-95, PIX, sugestao("a"), sugestao("b"))], t,
                     ofx((-95, PIX, ZETA), (-95, PIX, ZETA)))
    assert [(x.parcela, x.certo) for x in pares] == [("b", True)]


def test_gemeo_com_envio_incerto_impede_o_par():
    pares, _ = rodar([item(-95, PIX, sugestao("a"), sugestao("b"))], {"a": lido(), "b": lido()},
                     ofx((-95, PIX, ZETA)), incertos={"a"})
    assert pares == []


def test_gemeo_que_vence_outro_dia_so_deixa_o_do_html_e_desmarcado():
    t = {"a": lido(venc="2026-12-20"), "b": lido()}
    linha = [item(-95, PIX, sugestao("a"), sugestao("b"))]
    assert rodar(linha, t, ofx((-95, PIX, ZETA)))[0] == []
    pares, _ = rodar(linha, t, ofx((-95, PIX, ZETA)),
                     {"b": {"descricao": "RUA 1 QD 2 LT 3", "favorecido": "LOJA ZETA"}})
    assert [(x.parcela, x.certo) for x in pares] == [("b", False)]


@pytest.mark.parametrize("nome, k", [
    ("RUA 9 QD 8 LT 7 ZETA NF 10", {"documentNumber": "20"}),
    ("RUA 9 LT 7 PREFEITURA 10", {"documentNumber": "20", "fav": "PREFEITURA MUNICIPAL ALFA"})])
def test_descricao_de_convenio_que_contradiz_nao_casa_pelo_nome(nome, k):
    assert rodar([item(-95, CONV, sugestao("a", **k))], {"a": lido()}, ofx((-95, CONV, nome)))[0] == []


@pytest.mark.parametrize("banco, fav", [("Tintas Horizonte", "MADEIREIRA HORIZONTE"),
                                        ("Beltrano Quintela", "ZORAIDE QUINTELA")])
def test_sobrenome_em_comum_nao_prova(banco, fav):
    assert rodar([item(-95, PIX, sugestao("a", fav=fav))], {"a": lido()},
                 ofx((-95, PIX, f"Pix enviado {banco}")))[0] == []


def test_so_a_marca_em_comum_nasce_desmarcada():
    pares, _ = rodar([item(-95, PIX, sugestao("a", fav="HORIZONTE MADEIRAS"))], {"a": lido()},
                     ofx((-95, PIX, "Pix enviado Horizonte Tintas")))
    assert not any(x.certo for x in pares)


OBRA = "Mão de obra - 45 - Medição: 6"


@pytest.mark.parametrize("no_html, sai", [("RUA 1 QD 2 LT 3 C 45 M 6", [True]),
                                          ("RUA 1 QD 2 LT 3 C 45 M 7", []), (None, [False])])
def test_mestre_por_pix_confere_contrato_e_medicao(no_html, sai):
    html = {"a": {"descricao": no_html, "favorecido": "ZORAIDE QUINTELA"}} if no_html else {}
    pares, _ = rodar([item(-95, PIX, sugestao("a", fav="ZORAIDE QUINTELA"))],
                     {"a": lido(desc=OBRA)}, ofx((-95, PIX, "Pix enviado Zoraide Quintela")), html)
    assert [x.certo for x in pares] == sai


def test_numero_cortado_ao_meio_nasce_desmarcado():
    cc = "RUA 1 QD 2 LT 3 CASA AZUL"                    # 25 letras: "OC 1234" fecha 32
    s = sugestao("a")
    pares, _ = rodar([item(-95, CONV, s)], {"a": lido(cc=(cc,), oc="12345")},
                     ofx((-95, CONV, (cc + " OC 12345")[:32])))
    assert [x.certo for x in pares] == [False]


def test_linha_igual_ja_conciliada_com_texto_cortado_nao_casa():
    cc = "RUA 1 QD 2 LT 3 CASA AZUL"
    pares, _ = rodar([item(-95, CONV, sugestao("a"))], {"a": lido(cc=(cc,), oc="1299")},
                     ofx((-95, CONV, (cc + " OC 12345")[:31]), (-95, CONV, "RUA OUTRA LT 9 TAXA 777")))
    assert pares == []


def test_html_que_manda_pagar_outra_pessoa_ganha_do_fornecedor_do_erp():
    html = {"a": {"descricao": "X", "favorecido": "ZORAIDE QUINTELA (reembolso de LOJA ZETA)"}}
    pares, _ = rodar([item(-95, PIX, sugestao("a"))], {"a": lido()}, ofx((-95, PIX, ZETA)), html)
    assert not any(x.certo for x in pares)


def test_duas_linhas_e_dois_titulos_com_a_mesma_descricao_casam():
    nome = "RUA 1 QD 2 LT 3 VISTORIA DA CAIXA 8003022"
    html = {k: {"descricao": nome[:-1] + n, "favorecido": "BANCO"} for k, n in (("a", "1"), ("b", "2"))}
    s = [sugestao("a", fav="BANCO"), sugestao("b", fav="BANCO")]
    pares, _ = rodar([item(-95, BOLETO, *s), item(-95, BOLETO, *s)], {"a": lido(), "b": lido()},
                     ofx((-95, BOLETO, nome[:32]), (-95, BOLETO, nome[:32])), html)
    assert sorted((x.parcela, x.certo) for x in pares) == [("a", True), ("b", True)]


def test_rateio_que_soma_o_valor_entra_inteiro_no_pedido():
    s = sugestao("a", costCentreDetails=[{"work": {"id": w, "name": w}, "value": v}
                                         for w, v in (("L1", 47.5), ("L2", 47.5))])
    it = item(-95, PIX, s)
    pares, _ = rodar([it], {"a": lido(cc=("L1", "L2"))}, ofx((-95, PIX, ZETA)))
    assert [x.certo for x in pares] == [True]
    cm = p.corpo_do_pedido(it, "a", ou="O", conta_id="C", usuario="U")["transactionDTO"]["configuredMatch"]
    assert [c["value"] for c in cm["costCentreDetails"]] == [47.5, 47.5]


def test_outra_sugestao_ja_confirmada_e_recusada():
    it = item(-95, PIX, sugestao("a"), sugestao("b", confirmedMatch=True))
    with pytest.raises(p.FormatoNaoPrevisto):
        p.corpo_do_pedido(it, "a", ou="O", conta_id="C", usuario="U")


def test_html_que_mostra_o_titulo_em_outra_conta_impede():
    html = {"a": {"descricao": "RUA 1 QD 2 LT 3", "favorecido": "LOJA ZETA", "conta": "BETA SPE"}}
    linha = [item(-95, PIX, sugestao("a"))]
    pares, sobras = rodar(linha, {"a": lido()}, ofx((-95, PIX, ZETA)), html)
    assert pares == [] and "outra conta" in sobras[0].motivo
    html["a"]["conta"] = CONTA.lower() + " "
    assert rodar(linha, {"a": lido()}, ofx((-95, PIX, ZETA)), html)[0][0].certo


CORTE = "RUA 1 QD 2 LT 3 USO DO SOLO 3215"            # 32 letras; o banco cortou o número


def test_numero_cortado_que_so_um_titulo_do_html_comeca_igual_prova():
    html = {"a": {"descricao": CORTE + "88", "favorecido": "PREFEITURA"}}
    linha = [item(-95, CONV, sugestao("a"))]
    pares, _ = rodar(linha, {"a": lido()}, ofx((-95, CONV, CORTE)), html)
    assert [x.certo for x in pares] == [True]
    # outro título do HTML, nem sugerido, começa igual: alguém confere
    html["z"] = {"descricao": CORTE + "99", "favorecido": "PREFEITURA"}
    pares, _ = rodar(linha, {"a": lido()}, ofx((-95, CONV, CORTE)), html)
    assert [x.certo for x in pares] == [False]


def test_linha_igual_ja_conciliada_com_prova_do_html_nasce_desmarcada():
    html = {"a": {"descricao": CORTE + "88", "favorecido": "PREFEITURA"}}
    pares, _ = rodar([item(-95, CONV, sugestao("a"))], {"a": lido()},
                     ofx((-95, CONV, CORTE), (-95, CONV, "RUA OUTRA LT 9 TAXA 777")), html)
    assert [x.certo for x in pares] == [False]


# --------------------------------------- segunda revisão, 23/12/2026

def test_gemeo_pago_pelo_ofx_de_outra_conta_ou_sem_linha_sobrando_impede():
    linha = [item(-95, PIX, sugestao("a"), sugestao("b"))]
    duas = ofx((-95, PIX, ZETA), (-95, PIX, ZETA))
    for baixa, texto in ((_pago("OFX", conta="OUTRA"), duas), (_pago("OFX", dia="2026-12-21"), duas),
                         (_pago("OFX"), ofx((-95, PIX, ZETA)))):
        t = {"a": lido(paids=baixa, pendente=0), "b": lido()}
        assert rodar(linha, t, texto)[0] == []


@pytest.mark.parametrize("banco, fav", [
    ("Zoraide Quintela Prado", "BELTRANO QUINTELA PRADO"),
    ("Horizonte Quintela Tintas", "QUINTELA HORIZONTE MADEIRAS")])
def test_dois_sobrenomes_em_comum_pedem_conferencia(banco, fav):
    pares, _ = rodar([item(-95, PIX, sugestao("a", fav=fav))], {"a": lido()},
                     ofx((-95, PIX, f"Pix enviado {banco}")))
    assert not any(x.certo for x in pares)


def test_pix_sem_name_nasce_desmarcado():
    memo = "PIX ENVIADO BELTRANO QUINTELA"
    pares, _ = rodar([item(-95, memo, sugestao("a"))], {"a": lido()}, ofx((-95, memo, "")), NO_HTML)
    assert not any(x.certo for x in pares)


def test_medicao_cortada_pelo_banco_pede_conferencia():
    cc = "RUA 1 QD 2 LT 3 CASA AZ"
    nome = f"{cc} C 45 M 12"[:32]
    assert nome.endswith("M 1")
    pares, _ = rodar([item(-95, CONV, sugestao("a"))],
                     {"a": lido(cc=(cc,), desc="Mão de obra - 45 - Medição: 12")}, ofx((-95, CONV, nome)))
    assert [x.certo for x in pares] == [False]


def test_linha_igual_em_conta_que_nao_foi_lida_segura_o_par():
    par = p.Par(DIA, -9500, PIX, ZETA, "a", "LOJA ZETA", "L", "", "", "x")
    iguais = p.linhas_do_ofx([ofx((-95, PIX, "Pix enviado Outro"))])
    assert p.segurar_iguais([par], {"BETA": iguais})[0] == []
    assert "BETA" in p.segurar_iguais([par], {"BETA": iguais})[1][0].motivo
    outras = p.linhas_do_ofx([ofx((-96, PIX, ZETA))])
    assert p.segurar_iguais([par], {"BETA": outras}) == ([par], [])


def test_html_acusa_titulo_pago_no_banco_cuja_linha_sumiu():
    linhas = p.linhas_do_ofx([ofx((-95, PIX, ZETA), (-95, PIX, ZETA), (-40, PIX, "Pix enviado X"))])
    h = {k: {"descricao": k, "favorecido": "LOJA ZETA", "conta": c, "centavos": v, "vence": d}
         for k, c, v, d in (("a", CONTA, 9500, DIA), ("b", "BETA", 9500, DIA),
                            ("c", CONTA, 9500, "2026-12-21"), ("d", CONTA, 7700, DIA))}
    assert p.a_reler([], linhas, h, CONTA) == ["a"]
    assert p.a_reler([item(-95, PIX)] * 2, linhas, h, CONTA) == []
    aberto = {"plannedValue": 95.0, "pendingValue": 95.0, "paids": []}
    s = p.sumidas({"a": aberto}, h, DIA)
    assert s[0].centavos == -9500 and "aberto" in s[0].motivo
    assert p.sumidas({"a": {**aberto, "pendingValue": 0, "paids": [{}]}}, h, DIA) == []
