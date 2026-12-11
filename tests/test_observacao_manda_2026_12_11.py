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
                  cadastro="PIX EMAIL loja@exemplo.com")
    linha, = _linhas(res)
    assert linha["dados"] == CPF
    assert linha["reembolso_para"] == "FULANO DE TAL"


def test_pagar_via_pix_usa_a_chave_do_cadastro_no_lugar_do_boleto():
    res = _titulo("pagar via pix", cadastro="PIX EMAIL loja@exemplo.com",
                  anexos=[_anexo("BOLETO", tag="Boleto")])
    linha, = _linhas(res)
    assert linha["tipo"] == "Pix"
    assert linha["dados"] == "loja@exemplo.com"
    assert "NÃO pagar o boleto" in linha["obs"]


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
                  "AO BELTRANO", metodo="Pix", cadastro="PIX EMAIL loja@exemplo.com",
                  valor=14492.00, documento="1234")
    linha, = _linhas(res)
    assert linha["dados"] == "loja@exemplo.com"
    assert linha["pix_pela_observacao"] is False
    assert linha["status"] == "ATENÇÃO — pagar à mão"


def test_chave_so_citada_sem_ordem_de_pagar_nao_manda():
    assert relatorio.ordem_da_observacao("NF enviada para loja@exemplo.com", 10) == ""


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
