"""Conta PF/Moura Dantas bloqueada no ERP fica na lista da aba PF (18/12/2026).

Dados fictícios: o repositório é público."""
from tela_do_dia.pf_na_tela import adotar_bloqueadas, marcadas_depois
from pagamentos_dia import html_pf

ERP = [{"id": "a1", "nome": "MOURA DANTAS SICOOB 1111-1", "saldo": 10.0},
       {"id": "a2", "nome": "PESSOA FISICA - APENAS LANÇAMENTO", "saldo": None},
       {"id": "a3", "nome": "EMPRESA X - SICOOB", "saldo": 5.0}]
BLOQ = "MOURA DANTAS BANCO Y 9999"


def nomes(contas):
    return [c["nome"] for c in contas]


def test_conta_que_entrou_fora_da_lista_passa_a_morar_nela():
    contas = adotar_bloqueadas(ERP, novas=[BLOQ])
    assert BLOQ in html_pf.contas_da_aba(nomes(contas))
    nova = [c for c in contas if c["nome"] == BLOQ][0]
    assert nova["bloqueada"] is True and nova["id"] == ""


def test_lista_nova_do_erp_mantem_a_bloqueada_do_cache():
    cache = adotar_bloqueadas(ERP, novas=[BLOQ])
    cache[-1]["id"] = "id-da-bloqueada"
    depois = adotar_bloqueadas(ERP, cache)
    assert nomes(depois).count(BLOQ) == 1
    assert [c for c in depois if c["nome"] == BLOQ][0]["id"] == "id-da-bloqueada"


def test_conta_normal_do_cache_que_sumiu_do_erp_nao_volta():
    """Conta desativada (sem a marca de bloqueada) continua saindo."""
    cache = ERP + [{"id": "a9", "nome": "MOURA DANTAS DESATIVADA", "saldo": 0}]
    assert "MOURA DANTAS DESATIVADA" not in nomes(adotar_bloqueadas(ERP, cache))


def test_conta_fora_da_aba_nunca_e_adotada():
    """As particulares dos sócios, bloqueadas também, não entram."""
    contas = adotar_bloqueadas(ERP, novas=["FULANO - CONTA PESSOAL"])
    assert "FULANO - CONTA PESSOAL" not in nomes(contas)


def test_se_o_erp_volta_a_mostrar_vale_a_do_erp():
    cache = adotar_bloqueadas(ERP, novas=[BLOQ])
    erp_novo = ERP + [{"id": "b7", "nome": BLOQ, "saldo": 1.0}]
    depois = adotar_bloqueadas(erp_novo, cache)
    assert nomes(depois).count(BLOQ) == 1
    assert [c for c in depois if c["nome"] == BLOQ][0] == {"id": "b7", "nome": BLOQ, "saldo": 1.0}


def test_nao_repete_e_nao_mexe_na_entrada():
    original = [dict(c) for c in ERP]
    contas = adotar_bloqueadas(ERP, novas=[BLOQ, BLOQ, " " + BLOQ])
    assert nomes(contas).count(BLOQ) == 1
    assert ERP == original


def test_bloqueada_nova_nasce_marcada_e_a_desmarcada_fica_desmarcada():
    da_aba = html_pf.contas_da_aba(nomes(adotar_bloqueadas(ERP, novas=[BLOQ])))
    conhecidas = html_pf.contas_da_aba(nomes(ERP))
    assert BLOQ in marcadas_depois(da_aba, conhecidas, conhecidas)
    assert BLOQ not in marcadas_depois(da_aba, da_aba, [n for n in da_aba if n != BLOQ])


def test_html_marca_a_linha_da_conta_bloqueada_para_baixa_a_mao(tmp_path):
    from test_pf_conta_fora_da_lista import (ApiFalsa, _anexos, _dia, _ler, MD_FORA, PF,
                                             DESMARCADA)
    api = ApiFalsa(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF, MD_FORA],
                   contas_conhecidas=[PF, MD_FORA, DESMARCADA], contas_bloqueadas=[MD_FORA])
    gerado = html_pf.gravar(leitura.resultado, leitura.lancamentos, tmp_path,
                            leitura.periodo[0], leitura.periodo[1],
                            regras_pf=html_pf.RegrasPF(), contas_bloqueadas=[MD_FORA])
    texto = gerado.caminho.read_text(encoding="utf-8")
    assert texto.count("CONTA BLOQUEADA NO ERP") == 1
    assert "CONTA FORA DA LISTA" not in texto
