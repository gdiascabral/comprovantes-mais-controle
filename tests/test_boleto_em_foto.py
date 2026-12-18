# -*- coding: utf-8 -*-
"""Boleto que só veio em FOTO entra para pagar à mão (dono, 18/12/2026).

Duas contas de concessionária lançadas como "Boleto" tinham só a foto da
fatura em papel (linha digitável e QR Pix impressos). O ramo do Boleto só
aceita PDF, e sem o plano B que o ramo do Pix tem (`anexo_para_pagar_a_mao`)
as duas iam para NÃO ENTRARAM como "sem forma de pagar" todo dia, desde o
vencimento. O boleto em imagem tem de ficar na lista para alguém abrir e
pagar — nunca com o Copiar: linha de foto não se confia.

Nenhum dado real: nomes, valores e arquivos inventados. O repo é público.
"""
from pagamentos_dia import regras_pagamento as regras
from pagamentos_dia import relatorio


def anexo(nome, tag=None, ext=".jpg", url=None):
    return {"filename": nome, "tagName": tag, "extension": ext,
            "downloadUrl": url or f"https://exemplo.invalid/{nome}"}


def boleto(**extra):
    item = {"id": "b1", "tradePayableId": "b1", "paidTo": "Concessionaria X",
            "remainingValue": 210.55, "tradePayablePaymentMethod": "Boleto",
            "tradePayableAccount": {"name": "CONTA TESTE"},
            "costCentreDetails": [{"workName": "OBRA X"}]}
    item.update(extra)
    return item


def linhas(res):
    return next(iter(res.contas.values()))


def test_boleto_so_com_foto_entra_para_pagar_a_mao():
    res = relatorio.montar_registros([boleto()], {"b1": [anexo("IMG-20261211-WA0001")]}, {}, {})
    assert res.omitidos == []
    linha = linhas(res)[0]
    assert linha["dados"] == ""
    assert linha["status"].startswith("ATENÇÃO")
    assert "'IMG-20261211-WA0001'" in linha["obs"]


def test_varias_fotos_aponta_uma_delas():
    anexos = {"b1": [anexo("IMG-1"), anexo("IMG-2"), anexo("IMG-3")]}
    res = relatorio.montar_registros([boleto()], anexos, {}, {})
    assert res.omitidos == []
    assert "anexo '" in linhas(res)[0]["obs"]


def test_foto_de_comprovante_pelo_rotulo_continua_fora():
    anexos = {"b1": [anexo("pago", "Comprovante")]}
    res = relatorio.montar_registros([boleto()], anexos, {}, {})
    assert res.contas == {}
    assert res.omitidos[0]["motivo"] == regras.MOTIVO_SEM_PAGAR


def test_foto_com_texto_de_quem_ja_pagou_continua_fora():
    anexos = {"b1": [anexo("foto", url="uf")]}
    res = relatorio.montar_registros(
        [boleto()], anexos, {}, {"uf": "Comprovante de pagamento — boleto pago"})
    assert res.contas == {}


def test_pdf_que_nao_e_boleto_nao_vira_foto():
    """Só a FOTO ganha o plano B: a nota em PDF sozinha continua fora."""
    anexos = {"b1": [anexo("NF 1234", "Nota Fiscal", ext=".pdf", url="un")]}
    res = relatorio.montar_registros([boleto()], anexos, {}, {"un": "DANFE"})
    assert res.contas == {}


def test_foto_que_se_anuncia_boleto_continua_como_antes():
    """Foto com "fatura"/"boleto" no nome já entrava ("Boleto em imagem")."""
    res = relatorio.montar_registros([boleto()], {"b1": [anexo("fatura")]}, {}, {})
    assert "Boleto em imagem" in linhas(res)[0]["obs"]


def test_anexo_que_nao_e_foto_continua_fora():
    """Planilha, documento qualquer: o plano B é só da foto."""
    res = relatorio.montar_registros(
        [boleto()], {"b1": [anexo("planilha", ext=".xlsx")]}, {}, {})
    assert res.contas == {}


# Revisão de dinheiro de 18/12/2026.

def test_foto_de_comprovante_de_transferencia_continua_fora():
    anexos = {"b1": [anexo("IMG-1", url="u1")]}
    res = relatorio.montar_registros(
        [boleto()], anexos, {}, {"u1": "Comprovante de transferência Pix\nValor R$ 210,55"})
    assert res.contas == {}


def test_comprovante_de_pix_continua_fora():
    anexos = {"b1": [anexo("IMG-1", url="u1")]}
    res = relatorio.montar_registros(
        [boleto()], anexos, {}, {"u1": "Comprovante de Pix\nTransferência realizada"})
    assert res.contas == {}


def test_comprovante_ao_lado_da_foto_segura_a_linha():
    """Boleto e comprovante mandados juntos: conta paga sem baixa."""
    anexos = {"b1": [anexo("IMG-1", url="u1"), anexo("IMG-2", url="u2")]}
    res = relatorio.montar_registros(
        [boleto()], anexos, {}, {"u1": "Comprovante de pagamento boleto"})
    assert res.contas == {}


def test_fatura_com_historico_de_pagamento_entra():
    """'data do pagamento' no histórico da fatura não é comprovante."""
    anexos = {"b1": [anexo("IMG-1", url="u1")]}
    res = relatorio.montar_registros(
        [boleto()], anexos, {}, {"u1": "FATURA DE ENERGIA\nhistorico data do pagamento valor pago"})
    assert res.omitidos == []
    assert "'IMG-1'" in linhas(res)[0]["obs"]


def test_foto_de_autorizacao_nao_e_o_boleto():
    anexos = {"b1": [anexo("PAGAMENTO AUTORIZADO"), anexo("IMG-2")]}
    res = relatorio.montar_registros([boleto()], anexos, {}, {})
    assert "'IMG-2'" in linhas(res)[0]["obs"]
