"""A observação do lançamento manda na forma de pagar (dono, 11/12/2026).

O caso real: título de concessionária lançado como BOLETO, sem NF nem OC, com
uma foto da 2ª via anexada e a observação "Reembolso Pix <cpf> - <pessoa>" —
quem pagou a conta pediu o reembolso. A chave da observação só era usada em
título com NF/OC, e a linha caiu em NÃO ENTRARAM como "sem forma de pagar".
Ficou 5 dias sem pagar. Regra do dono: "tem que ler a observação SEMPRE … se
tiver algo falando de pagamento lá ('pagar via pix', 'reembolsar xxx'), essa
informação tem que sobrepor a forma de pagar do cadastro".

Dados fictícios (CPF/CNPJ com DV válido, nenhum nome real).
"""
from pagamentos_dia import html_pf, relatorio

from test_regras_14_10 import _anexo, _lanc, _linhas

CPF = "11144477735"


def _titulo(comentario, *, metodo="Boleto", cadastro=None, valor=46.52,
            anexos=None, documento="", favorecido="CONCESSIONARIA DE AGUA"):
    item = _lanc(favorecido=favorecido, tradePayablePaymentMethod=metodo,
                 paidToBankAccount=cadastro, documentNumber=documento,
                 remainingValue=valor)
    anexos = anexos if anexos is not None else [_anexo("2a via", ext=".jpg")]
    return relatorio.montar_registros([item], {"T-L1": anexos},
                                      {"L1": {"comment": comentario}}, {})


# --------------------------------------------------------------------------
# O caso real
# --------------------------------------------------------------------------
def test_reembolso_pix_da_observacao_paga_titulo_de_boleto_sem_nf_nem_oc():
    res = _titulo(f"Reembolso Pix {CPF} - Fulano de Tal Silva")
    assert res.omitidos == []
    linha, = _linhas(res)
    assert linha["tipo"] == "Pix"
    assert linha["dados"] == CPF
    assert linha["pix_pela_observacao"] is True
    assert linha["nome_da_observacao"] == "Fulano de Tal Silva"
    assert linha["reembolso_para"] == "Fulano de Tal Silva"
    # Continua à mão: fora da remessa, quem paga confere o nome no banco.
    assert linha["status"] == "ATENÇÃO — pagar à mão"
    assert "NÃO pagar o boleto" in linha["obs"]


def test_a_observacao_ganha_da_chave_do_cadastro():
    res = _titulo(f"REEMBOLSAR FULANO DE TAL PIX CPF {CPF}", metodo="Pix",
                  cadastro="PIX EMAIL loja@exemplo.test")
    linha, = _linhas(res)
    assert linha["dados"] == CPF
    assert linha["reembolso_para"] == "FULANO DE TAL"


def test_pagar_via_pix_usa_a_chave_do_cadastro_no_lugar_do_boleto():
    res = _titulo("pagar via pix", cadastro="PIX EMAIL loja@exemplo.test",
                  anexos=[_anexo("BOLETO", tag="Boleto")])
    linha, = _linhas(res)
    assert linha["tipo"] == "Pix"
    assert linha["dados"] == "loja@exemplo.test"
    assert "NÃO pagar o boleto" in linha["obs"]
    # À mão: fora da remessa (revisão de dinheiro, 11/12/2026, achado 1).
    assert linha["status"] == "ATENÇÃO — pagar à mão"


# --------------------------------------------------------------------------
# Falha fechada: a ordem de pagar só PARTE não leva o título inteiro
# --------------------------------------------------------------------------
def test_valor_escrito_diferente_nao_vira_a_forma_de_pagar():
    o = relatorio.ordem_da_observacao
    assert o(f"PAGAR 8.000,00 PARA FULANO PIX {CPF}", 14492.00) == ""
    assert o(f"PAGAR 46,52 PARA FULANO PIX {CPF}", 46.52) == CPF


def test_diferenca_ou_restante_nao_vira_a_forma_de_pagar():
    o = relatorio.ordem_da_observacao
    assert o(f"PAGAR PARA FULANO PIX {CPF} / A DIFERENÇA AO BELTRANO", 100) == ""
    assert o(f"REEMBOLSAR O RESTANTE A FULANO PIX {CPF}", 100) == ""


def test_parte_para_outra_pessoa_continua_a_mao_pelo_cadastro():
    res = _titulo(f"PAGAR 8.000,00 PARA FULANO PIX {CPF} / APENAS A DIFERENÇA "
                  "AO BELTRANO", metodo="Pix", cadastro="PIX EMAIL loja@exemplo.test",
                  valor=14492.00, documento="1234")
    linha, = _linhas(res)
    assert linha["dados"] == "loja@exemplo.test"
    assert linha["pix_pela_observacao"] is False
    assert linha["status"] == "ATENÇÃO — pagar à mão"


def test_chave_so_citada_sem_ordem_de_pagar_nao_manda():
    assert relatorio.ordem_da_observacao("NF enviada para loja@exemplo.test", 10) == ""


def test_cpf_que_nao_fecha_o_dv_nao_manda():
    assert relatorio.ordem_da_observacao("Reembolso Pix 11144477700 - Fulano", 10) == ""


def test_duas_chaves_nao_escolhem_nenhuma():
    assert relatorio.ordem_da_observacao(
        f"REEMBOLSAR FULANO PIX {CPF} OU PIX 11.222.333/0001-81", 10) == ""


def test_titulo_ja_pago_nao_muda():
    item = _lanc(tradePayablePaymentMethod="Boleto", paidToBankAccount=None,
                 documentNumber="", paid=True)
    res = relatorio.montar_registros([item], {"T-L1": [_anexo("2a via", ext=".jpg")]},
                                     {"L1": {"comment": f"Reembolso Pix {CPF}"}}, {})
    for linha in _linhas(res):
        assert linha["pix_pela_observacao"] is False


# --------------------------------------------------------------------------
# HTML das PF: QR pela chave da observação, atrás do "conferi"
# --------------------------------------------------------------------------
def test_html_pf_monta_o_qr_da_chave_da_observacao_escondido():
    linha, = _linhas(_titulo(f"Reembolso Pix {CPF} - Fulano de Tal Silva"))
    it = html_pf.item_do_registro("PF", linha)
    assert it.escondido is True
    assert it.codigos, it.alertas
    _, br, _, chave = it.codigos[0]
    assert chave == CPF
    assert "FULANO" in br.upper()
    assert any("OBSERVAÇÃO" in a for a in it.alertas)
    assert not any("NÃO PAGAR POR AQUI" in a for a in it.alertas)


def test_html_pf_sem_a_marca_continua_bloqueando_o_a_mao():
    linha, = _linhas(_titulo(f"Reembolso Pix {CPF} - Fulano de Tal Silva"))
    linha = dict(linha, pix_pela_observacao=False)
    it = html_pf.item_do_registro("PF", linha)
    assert it.codigos == []
    assert any("NÃO PAGAR POR AQUI" in a for a in it.alertas)


# --------------------------------------------------------------------------
# Revisão de dinheiro de 11/12/2026
# --------------------------------------------------------------------------
def test_pagamento_ja_feito_ou_negado_nao_manda_pagar():
    o, via = relatorio.ordem_da_observacao, relatorio.observacao_manda_pix_do_cadastro
    assert o(f"Pgto feito via Pix CPF {CPF} em 05/12", 10) == ""
    assert o(f"Reembolso Pix {CPF} já pago", 10) == ""
    assert not via("NÃO pagar via pix, só boleto")
    assert not via("pagar via pix efetuado em 05/12")
    assert via("pagar via pix")


def test_chave_solta_no_texto_nao_vira_ordem():
    o = relatorio.ordem_da_observacao
    assert o("Boleto enviado para financeiro@loja.test, pagamento dia 15", 10) == ""
    assert o("Contato p/ pagar: (62) 99999-8888", 10) == ""
    assert o("NF de devolução enviada a compras@loja.test", 10) == ""


def test_valor_sem_centavos_e_resto_fecham_a_regra():
    o = relatorio.ordem_da_observacao
    assert o(f"PAGAR R$ 8.000 PARA FULANO PIX {CPF}", 14492) == ""
    assert o(f"PAGAR 8000 reais PARA FULANO PIX {CPF}", 14492) == ""
    assert o(f"PAGAR PARA FULANO PIX {CPF} E O RESTO AO BELTRANO", 100) == ""
    assert o(f"PAGAR 50% PARA FULANO PIX {CPF}", 100) == ""


def test_telefone_so_vale_declarado():
    o = relatorio.ordem_da_observacao
    assert o("Reembolso Pix 62999998888 - Fulano", 10) == ""
    assert o("Reembolso Pix celular 62999998888 - Fulano", 10) == "62999998888"


def test_ordem_da_observacao_ganha_do_socio_e_tira_o_status_de_socio(tmp_path):
    import test_reembolso_socio_e_autorizado as t
    cad = t._cadastro(tmp_path, t.SOCIOS)
    item = t._lanc()
    res = relatorio.montar_registros(
        [item], t.OC, {item["id"]: {"comment": f"REEMBOLSAR FULANO PIX {CPF}"}}, {},
        cadastro_reembolso=cad)
    linha = t._linha(res)
    assert linha["dados"] == CPF
    assert linha["reembolso_socio"] is False
    assert linha["status"].startswith("ATENÇÃO")
    assert "PAGAR À MÃO" in linha["obs"]


def test_html_pf_acusa_a_mesma_chave_e_valor_em_dois_lancamentos():
    linhas = []
    for ident in ("L1", "L2"):
        item = _lanc(ident=ident, favorecido="CONCESSIONARIA DE AGUA",
                     tradePayablePaymentMethod="Boleto", paidToBankAccount=None,
                     documentNumber="", remainingValue=46.52)
        res = relatorio.montar_registros(
            [item], {f"T-{ident}": [_anexo("2a via", ext=".jpg")]},
            {ident: {"comment": f"Reembolso Pix {CPF} - Fulano de Tal"}}, {})
        linhas += [("PF", r) for r in _linhas(res)]
    its = html_pf.itens(linhas)
    assert all(any("MESMA CHAVE E VALOR" in a for a in it.alertas) for it in its)


def test_pix_separado_da_chave_por_pontuacao_nao_vira_ordem():
    o = relatorio.ordem_da_observacao
    assert o("Pagar via pix; dúvidas financeiro@loja.test", 10) == ""
    assert o("PAGAR PARA EMPRESA EXEMPLO PIX: 11.222.333/0001-81", 10) == "11.222.333/0001-81"


def test_reais_sem_ponto_nao_sao_cortados():
    o = relatorio.ordem_da_observacao
    assert o(f"Reembolsar R$ 8000 pix {CPF}", 800) == ""
    assert o(f"Reembolsar R$ 1500,00 pix {CPF}", 1500) == CPF
