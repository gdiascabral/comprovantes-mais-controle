# -*- coding: utf-8 -*-
"""Aporte, transferência e distribuição como PAGAMENTO da conta de onde o
dinheiro SAI, e o aporte de fora como mensagem pronta para pedir.

Dono, 25/11/2026: "inclua os aportes dentro da lista e valor de pgtos da
conta". Dono, 03/12/2026: "as transf entre contas pode colocar na lista de
pagamento de quem vai mandar, já deixei de transferir umas 2x … por não
aparecer lá", "só para copiar e colar chave valor e descrição" e "faça a
distribuição igual ao aporte". Nada disso vai para `Resultado.contas`
(remessa/planilha). Tudo fictício, inclusive chaves e CNPJ."""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from pagamentos_dia import html_pagamentos as hp
from pagamentos_dia import modelos_html, pix_contas, qr_pix
from tests.test_html_pagamentos import _gravar, _json, _ler, _resultado

APORTE = {"de": "CONTA ALFA - SICOOB", "para": "CONTA GAMA - SICOOB",
          "tipo": "Aporte (aba Regras)", "valor": Decimal("400.00")}
TRANSF = {"de": "CONTA ALFA - SICOOB", "para": "CONTA BETA - INTER",
          "tipo": "Transferência entre contas", "valor": Decimal("0.10")}
DISTRIB = {"de": "CONTA ALFA - SICOOB", "para": "SOCIO FICTICIO",
           "tipo": "Distribuição de lucros", "valor": Decimal("0.20")}
FORA = {"de": "DIRETOR FICTICIO", "para": "CONTA GAMA - SICOOB",
        "tipo": "Aporte que entra na mãe", "valor": Decimal("1500.00")}

UUID = "0a1b2c3d-1111-4222-8333-444455556666"
CNPJ = "11.222.333/0001-81"          # o CNPJ de exemplo de sempre
GAMA = {"nomes": ["Conta Gama - Sicoob", "GAMA PELO ERP"], "curto": "GAMA SICOOB",
        "titulo": "Subconta Gama - QD 1 LT 2", "titular": "EMPRESA GAMA LTDA",
        "documento": CNPJ, "banco": "756 - Sicoob", "agencia": "0001",
        "conta": "12.345-6", "chave": UUID}
BETA = {"nomes": ["CONTA BETA - INTER"], "curto": "BETA INTER", "titular": "EMPRESA BETA",
        "documento": CNPJ, "banco": "077 - Inter", "agencia": "0001", "conta": "999-9",
        "chave": CNPJ}
SOCIO = {"nomes": ["SOCIO FICTICIO"], "titular": "SOCIO FICTICIO DA SILVA",
         "chave": "socio@exemplo.com"}


def _cadastro(tmp_path, *contas):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / pix_contas.ARQ).write_text(
        json.dumps({"contas": list(contas)}, ensure_ascii=False), encoding="utf-8")
    cad, aviso = pix_contas.carregar(tmp_path)
    assert aviso == ""
    return cad


@pytest.fixture
def cadastro(tmp_path):
    return _cadastro(tmp_path / "cad", GAMA, BETA, SOCIO)


def _conta(dados, nome):
    return next(c for c in dados["contas"] if c["nome"] == nome)


def _dados(g):
    return _json(_ler(g.geral), "DATA")


# -------------------------------------------------- a linha na conta que manda
def test_aporte_vira_linha_de_pagamento_com_chave_valor_descricao_e_qr(tmp_path, cadastro):
    sem = _dados(_gravar(tmp_path / "s"))
    g = _gravar(tmp_path / "c", movimentos=[APORTE], cadastro=cadastro)
    dados = _dados(g)
    alfa = _conta(dados, "CONTA ALFA - SICOOB")
    assert alfa["entries"] == _conta(sem, "CONTA ALFA - SICOOB")["entries"]
    [linha] = alfa["aportes"]
    assert linha["aporte"] is True and linha["tipo"] == "Aporte"
    assert linha["chave"] == UUID and linha["favorecido"] == "EMPRESA GAMA LTDA"
    assert linha["para"] == "CONTA GAMA - SICOOB" and linha["aviso_pix"] == ""
    assert linha["valor"] == "400,00" and linha["centavos"] == 40000
    assert linha["descricao"] == "APORTE CONTA ALFA SICOOB PARA GAMA SICOOB"
    br = linha["pix_montado"]
    assert qr_pix.valido(br) and UUID in br and "5406400.00" in br
    assert "nivel" not in linha
    # total da conta: 0,10 + 0,20 + 1.234,56 + 400,00
    assert alfa["total"] == "1.634,86"
    assert _conta(dados, "CONTA BETA - INTER") == _conta(sem, "CONTA BETA - INTER")
    assert dados["movimentos"] == [] and dados["pedidos"] == []
    assert g.total == Decimal("1634.86") + Decimal("99.99")
    assert g.aportes_na_conta == 1 and g.total_aportes_na_conta == Decimal("400.00")


def test_transferencia_e_distribuicao_tambem_sao_linha_da_conta_que_manda(tmp_path, cadastro):
    g = _gravar(tmp_path, movimentos=[TRANSF, DISTRIB], cadastro=cadastro)
    dados = _dados(g)
    transf, distrib = _conta(dados, "CONTA ALFA - SICOOB")["aportes"]
    assert (transf["tipo"], distrib["tipo"]) == ("Transf.", "Distrib.")
    assert transf["descricao"] == "TRANSF CONTA ALFA SICOOB PARA BETA INTER"
    assert distrib["descricao"] == "DISTRIBUICAO CONTA ALFA SICOOB PARA SOCIO FICTICIO"
    assert transf["chave"] == "11222333000181" and distrib["chave"] == "socio@exemplo.com"
    assert dados["movimentos"] == []
    assert g.total_aportes_na_conta == Decimal("0.30")


def test_conta_sem_pagamento_no_dia_ganha_bloco_para_nada_ficar_para_tras(tmp_path, cadastro):
    mov = dict(TRANSF, de="Mãe - Inter", valor=Decimal("50000.00"))
    outro = dict(APORTE, de="mae -  inter", valor=Decimal("1.00"))
    g = _gravar(tmp_path, movimentos=[mov, outro], cadastro=cadastro,
                rotulos=["Mãe - Inter", "Outra - Sicoob"], primeiras=["Mãe - Inter"])
    dados = _dados(g)
    assert [c["nome"] for c in dados["contas"]].count("Mãe - Inter") == 1
    mae = dados["contas"][0]               # quem manda vem primeiro
    assert mae["nome"] == "Mãe - Inter" and mae["entries"] == [] and len(mae["aportes"]) == 2
    assert mae["total"] == "50.001,00" and mae["vencidos"] == 0
    assert "Outra - Sicoob" not in [c["nome"] for c in dados["contas"]]
    assert g.contas == 3 and g.total_aportes_na_conta == Decimal("50001.00")


def test_bloco_novo_da_moura_dantas_continua_por_ultimo(tmp_path, cadastro):
    g = _gravar(tmp_path, movimentos=[dict(TRANSF, de="MOURA DANTAS X")], cadastro=cadastro,
                rotulos=["MOURA DANTAS X"], primeiras=["MOURA DANTAS X"])
    assert _dados(g)["contas"][-1]["nome"] == "MOURA DANTAS X"


def test_id_e_estavel_nao_colide_e_separa_os_tipos(tmp_path):
    movs = [APORTE, dict(APORTE), dict(APORTE, tipo="Transferência entre contas")]
    g = _gravar(tmp_path, movimentos=movs)
    ids = [e["id"] for e in _conta(_dados(g), "CONTA ALFA - SICOOB")["aportes"]]
    assert ids == ["aporte:CONTA ALFA - SICOOB:CONTA GAMA - SICOOB:40000:1",
                   "aporte:CONTA ALFA - SICOOB:CONTA GAMA - SICOOB:40000:2",
                   "transf:CONTA ALFA - SICOOB:CONTA GAMA - SICOOB:40000:1"]
    # gerar de novo dá os mesmos ids (a marca PAGO sobrevive)
    g2 = _gravar(tmp_path / "2", movimentos=movs)
    assert [e["id"] for e in _conta(_dados(g2), "CONTA ALFA - SICOOB")["aportes"]] == ids


def test_casa_a_conta_pelo_rotulo_do_painel_sem_acento_nem_caixa(tmp_path):
    g = _gravar(tmp_path, movimentos=[dict(APORTE, de="  rotulo   alfa ")],
                rotulos=["ROTULO ALFA"],
                rotulo_de=lambda conta: "ROTULO ALFA" if "ALFA" in conta else "")
    dados = _dados(g)
    assert len(_conta(dados, "CONTA ALFA - SICOOB")["aportes"]) == 1
    assert len(dados["contas"]) == 2 and dados["movimentos"] == []


def test_nome_exato_do_erp_vence_o_rotulo_do_painel(tmp_path):
    # o rótulo de ALFA é igual ao NOME de BETA: `de` = nome de BETA -> BETA
    g = _gravar(tmp_path, movimentos=[dict(APORTE, de="CONTA BETA - INTER")],
                rotulo_de=lambda c: "CONTA BETA - INTER" if "ALFA" in c else "")
    dados = _dados(g)
    assert not _conta(dados, "CONTA ALFA - SICOOB").get("aportes")
    assert len(_conta(dados, "CONTA BETA - INTER")["aportes"]) == 1


# ------------------------------------------------------- o que fica informativo
def test_rotulo_que_aponta_para_duas_contas_e_ambiguo(tmp_path):
    g = _gravar(tmp_path, movimentos=[dict(APORTE, de="ROTULO COMUM")],
                rotulos=["ROTULO COMUM"], rotulo_de=lambda c: "ROTULO COMUM")
    dados = _dados(g)
    assert all(not c.get("aportes") for c in dados["contas"])
    assert dados["movimentos"][0]["aviso"] == hp.AVISO_AMBIGUO
    assert g.total_aportes_na_conta == 0


def test_transferencia_e_distribuicao_de_conta_desconhecida_avisam(tmp_path, cadastro):
    movs = [dict(TRANSF, de="CONTA INEXISTENTE"), dict(DISTRIB, de="CONTA INEXISTENTE")]
    g = _gravar(tmp_path, movimentos=movs, cadastro=cadastro)
    dados = _dados(g)
    assert [m["aviso"] for m in dados["movimentos"]] == [hp.AVISO_SEM_CONTA] * 2
    assert dados["pedidos"] == [] and g.movimentos == 2
    assert any("sem conta certa" in x and "R$ 0,30" in x for x in g.registro())


def test_so_tipo_declarado_vira_pagamento(tmp_path, cadastro):
    from tela_do_dia import decisoes as dc
    assert dc._tipo_da_regra("aporte de capital") == dc.TIPO_APORTE_REGRAS
    movs = [dict(APORTE, tipo=dc._tipo_da_regra("Reserva")),
            dict(APORTE, tipo=dc._tipo_da_regra(""))]
    g = _gravar(tmp_path, movimentos=movs, cadastro=cadastro)
    dados = _dados(g)
    assert all(not c.get("aportes") for c in dados["contas"])
    assert len(dados["movimentos"]) == 2 and dados["pedidos"] == []


def test_movimentos_do_html_continua_so_com_cinco_chaves():
    assert set(hp.movimentos_do_html([APORTE])[0]) == {
        "de", "para", "tipo", "valor", "centavos"}


# --------------------------------------------------------- o cadastro das chaves
def test_sem_cadastro_a_linha_sai_mesmo_assim_com_aviso(tmp_path):
    g = _gravar(tmp_path, movimentos=[APORTE])
    [linha] = _conta(_dados(g), "CONTA ALFA - SICOOB")["aportes"]
    assert linha["chave"] == linha["pix_montado"] == linha["dados_banco"] == ""
    assert linha["aviso_pix"] == pix_contas.AVISO_SEM_CADASTRO
    assert linha["favorecido"] == "CONTA GAMA - SICOOB"
    assert g.total_aportes_na_conta == Decimal("400.00")
    assert any("CONTA GAMA - SICOOB: sem chave" in x for x in g.registro())


def test_conta_sem_chave_usa_agencia_e_conta(tmp_path):
    cad = _cadastro(tmp_path / "cad", dict(GAMA, chave=""))
    [linha] = _conta(_dados(_gravar(tmp_path, movimentos=[APORTE], cadastro=cad)),
                     "CONTA ALFA - SICOOB")["aportes"]
    assert linha["chave"] == "" and linha["pix_montado"] == ""
    assert linha["aviso_pix"] == pix_contas.AVISO_SEM_CHAVE
    assert linha["dados_banco"] == (
        f"Agência 0001 · Conta 12.345-6 · 756 - Sicoob · CNPJ: {CNPJ} · EMPRESA GAMA LTDA")


@pytest.mark.parametrize("ruim", [
    UUID.replace("0a1b", "Oa1b"),                 # letra O no lugar do zero
    UUID.replace("6666", "666" + chr(0x431)),     # letra de outro alfabeto
    UUID + "7", "x " + UUID,                      # sobra em volta
    "11.222.333/0001-82",                         # dígito verificador
])
def test_chave_torta_nunca_vira_copiar_nem_qr(tmp_path, ruim):
    cad = _cadastro(tmp_path / "cad", dict(GAMA, chave=ruim))
    g = _gravar(tmp_path, movimentos=[APORTE, FORA], cadastro=cad)
    dados = _dados(g)
    [linha] = _conta(dados, "CONTA ALFA - SICOOB")["aportes"]
    assert linha["chave"] == "" and linha["pix_montado"] == ""
    assert linha["aviso_pix"] == pix_contas.AVISO_CHAVE_RUIM and linha["dados_banco"]
    [pedido] = dados["pedidos"]
    assert ruim not in pedido["mensagem"] and "Chave Pix" not in pedido["mensagem"]
    assert "Conta corrente: 12.345-6" in pedido["mensagem"]
    assert pedido["aviso"] == pix_contas.AVISO_CHAVE_RUIM


def test_nome_parecido_nao_casa_e_nome_repetido_nao_escolhe(tmp_path):
    cad = _cadastro(tmp_path / "cad", GAMA, dict(BETA, nomes=["REPETIDA"]),
                    dict(GAMA, nomes=["Repetida"]))
    assert pix_contas.achar(cad, "CONTA GAMA") == ({}, pix_contas.AVISO_SEM_CADASTRO)
    assert pix_contas.achar(cad, "repetida") == ({}, pix_contas.AVISO_REPETIDO)
    assert pix_contas.achar(cad, " conta  gama - sicoob")[0]["chave"] == UUID


def test_cpf_de_onze_digitos_so_com_o_tipo_declarado():
    reg = {"chave": "111.444.777-35", "tipo": ""}
    assert pix_contas.chave_boa(reg) == "11144477735"
    assert pix_contas.chave_boa({"chave": "(62) 99999-0000", "tipo": ""}) == "+5562999990000"
    cad = {"S": dict.fromkeys(pix_contas._CAMPOS, "") | {"chave": "+5562999990000"}}
    linha = pix_contas.dados_da_linha("APORTE", "A", "S", 100, cad, 100)
    assert linha["chave"] == "62999990000" and "+5562999990000" in linha["pix_montado"]


@pytest.mark.parametrize("texto", [None, "{torto", "[]", '{"contas": {}}'])
def test_arquivo_ausente_ou_ilegivel_nao_derruba_e_avisa(tmp_path, texto):
    if texto is not None:
        (tmp_path / pix_contas.ARQ).write_text(texto, encoding="utf-8")
    cad, aviso = pix_contas.carregar(tmp_path)
    assert cad == {} and pix_contas.ARQ in aviso


def test_descricao_corta_em_palavra_e_nao_termina_em_para():
    cad = {"A": {"curto": "ALFA"}, "B": {"curto": "Beta & Cia"}}
    assert pix_contas.descricao("APORTE", "a", "b", cad, 100) == "APORTE ALFA PARA BETA CIA"
    assert pix_contas.descricao("APORTE", "a", "b", cad, 18) == "APORTE ALFA"
    assert pix_contas.descricao("APORTE", "a", "b", cad, 23) == "APORTE ALFA PARA BETA"


def test_faixa_de_lotes_nao_se_parte():
    cad = {"B": {"curto": "QD 98 LT 10-11"}}
    assert pix_contas.descricao("APORTE", "A", "B", cad, 100) == "APORTE A PARA QD 98 LT 10 E 11"
    assert pix_contas.descricao("APORTE", "A", "B", cad, 27) == "APORTE A PARA QD 98 LT"


# ------------------------------------------- revisão de dinheiro (03/12/2026)
#: 14, 11 e 10 algarismos: saíam só com eles, cara de CNPJ, CPF e telefone.
_CHAVES_DE_POUCOS_DIGITOS = ["b9fad67e-4ba9-47c3-acf4-5ccbfb8a99a2",
                             "1a1b2c3d-abcd-4abc-8def-aabb55667cdd",
                             "0a1b2c3d-abcd-4abc-8def-aabb5566ccdd"]


@pytest.mark.parametrize("uuid", _CHAVES_DE_POUCOS_DIGITOS)
def test_chave_aleatoria_e_copiada_inteira(tmp_path, uuid):
    assert hp.dado_para_colar("Pix", uuid) == uuid          # vale para toda linha
    cad = _cadastro(tmp_path / "cad", dict(GAMA, chave=uuid))
    [linha] = _conta(_dados(_gravar(tmp_path, movimentos=[APORTE], cadastro=cad)),
                     "CONTA ALFA - SICOOB")["aportes"]
    assert linha["chave"] == uuid and uuid in linha["pix_montado"]


def test_distribuicao_a_mao_que_a_regras_ja_define_nao_e_paga_duas_vezes(tmp_path, cadastro):
    from types import SimpleNamespace as N

    from tela_do_dia import decisoes as dc
    regra = N(destino="SOCIO FICTICIO", aportador="CONTA ALFA - SICOOB",
              tipo="Distribuição", do_painel=True)
    for a_mao in ("1000.00", "700.00"):
        movs = dc.movimentos_do_dia(
            (), [("CONTA ALFA - SICOOB", "SOCIO FICTICIO", Decimal(a_mao))],
            definidos={("SOCIO FICTICIO", "CONTA ALFA - SICOOB"): Decimal("1000.00")},
            regras=[regra], rotulos=["CONTA ALFA - SICOOB"])
        g = _gravar(tmp_path / a_mao, movimentos=movs, cadastro=cadastro)
        dados = _dados(g)
        [linha] = _conta(dados, "CONTA ALFA - SICOOB")["aportes"]
        assert linha["centavos"] == 100000 and g.total_aportes_na_conta == Decimal("1000.00")
        [m] = dados["movimentos"]
        assert "em dobro" in m["aviso"]


def test_aporte_de_conta_propria_com_nome_torto_nao_vira_pedido(tmp_path, cadastro):
    from types import SimpleNamespace as N

    from tela_do_dia import decisoes as dc
    regra = N(destino="CONTA GAMA - SICOOB", aportador="CONTA ALFA SICOOB",
              tipo="Aporte", do_painel=True)
    movs = dc.movimentos_do_dia((), (), definidos={
        ("CONTA GAMA - SICOOB", "CONTA ALFA SICOOB"): Decimal("50000.00")},
        regras=[regra], rotulos=["CONTA ALFA - SICOOB"])
    g = _gravar(tmp_path, movimentos=movs, rotulos=["CONTA ALFA - SICOOB"], cadastro=cadastro)
    dados = _dados(g)
    assert dados["pedidos"] == []
    assert dados["movimentos"][0]["aviso"] == hp.AVISO_SEM_CONTA
    assert any("[!]" in x and "R$ 50.000,00" in x for x in g.registro())


def test_mesmo_valor_para_o_mesmo_recebedor_ja_lancado_no_erp_avisa(tmp_path, cadastro):
    from tests.test_html_pagamentos import _linha
    res = _resultado(**{"CONTA ALFA - SICOOB": [_linha("SOCIO FICTICIO", 0.2, "900")]})
    g = _gravar(tmp_path, resultado=res, movimentos=[DISTRIB, TRANSF], cadastro=cadastro)
    distrib, transf = _conta(_dados(g), "CONTA ALFA - SICOOB")["aportes"]
    assert distrib["aviso"] == hp.AVISO_JA_NO_ERP and transf["aviso"] == ""
    assert any(hp.AVISO_JA_NO_ERP in x for x in g.registro())


def test_modelo_avisa_a_marca_de_outro_valor_e_separa_por_quem_manda():
    assert "marcaDeOutroValor(e)" in _funcao("linhaDoAporte")
    assert "checkedState" in _funcao("marcaDeOutroValor")
    assert "p.de === de" in _funcao("renderPedidos")


def test_frame_pergunta_quando_o_arquivo_do_dia_nao_abriu():
    fonte = (Path(__file__).resolve().parents[1] / "tela_do_dia" / "frame.py"
             ).read_text(encoding="utf-8")
    i = fonte.index("def _gerar_html")
    assert "self._dia_bloqueado and not messagebox.askyesno" in fonte[i:i + 900]


def test_arquivo_das_chaves_esta_fora_do_repositorio():
    raiz = Path(__file__).resolve().parents[1]
    assert "pix_contas*.json*" in (raiz / ".gitignore").read_text(encoding="utf-8").splitlines()


# --------------------------------------------------------------- aportes a pedir
def test_aporte_de_fora_vira_pedido_com_a_mensagem_pronta(tmp_path, cadastro):
    g = _gravar(tmp_path, movimentos=[FORA], cadastro=cadastro, rotulos=["CONTA GAMA - SICOOB"])
    sem = _gravar(tmp_path / "s")
    dados = _dados(g)
    assert dados["contas"] == _dados(sem)["contas"] and dados["movimentos"] == []
    [pedido] = dados["pedidos"]
    assert pedido["de"] == "DIRETOR FICTICIO" and pedido["aviso"] == ""
    assert pedido["mensagem"] == (
        "*Subconta Gama - QD 1 LT 2*\n*Valor do aporte: R$ 1.500,00*\n"
        f"Chave Pix: {UUID}\n\nEMPRESA GAMA LTDA\nCNPJ: {CNPJ}\n"
        "Banco: 756 - Sicoob\nAgência/Cooperativa: 0001\nConta corrente: 12.345-6")
    assert g.total == sem.total and g.pedidos == 1 and g.total_pedidos == Decimal("1500.00")
    assert any("aportes a pedir" in x and "R$ 1.500,00" in x for x in g.registro())


def test_de_fora_da_tela_tambem_vira_pedido_e_sem_cadastro_nao_tem_mensagem(tmp_path):
    from tela_do_dia import decisoes as dc
    mov = dict(FORA, de=dc.DE_FORA, tipo=dc.TIPO_APORTE_NA_MAE)
    [pedido] = _dados(_gravar(tmp_path, movimentos=[mov]))["pedidos"]
    assert pedido["mensagem"] == "" and pedido["aviso"] == pix_contas.AVISO_SEM_CADASTRO
    assert pedido["titulo"] == "CONTA GAMA - SICOOB"


# ------------------------------------------------- fora da remessa e do banco
def test_nada_vai_para_o_resultado_da_remessa(tmp_path, cadastro):
    res = _resultado()
    antes = {k: list(v) for k, v in res.contas.items()}
    _gravar(tmp_path, resultado=res, movimentos=[APORTE, TRANSF, DISTRIB, dict(TRANSF, de="MAE")],
            rotulos=["MAE"], cadastro=cadastro)
    assert {k: list(v) for k, v in res.contas.items()} == antes


def test_conferencia_de_agendamentos_ignora_as_linhas_e_o_bloco_novo(tmp_path, cadastro):
    from pagamentos_dia import agendamentos_sicoob as A
    g = _gravar(tmp_path, movimentos=[APORTE, dict(TRANSF, de="MAE - SICOOB")],
                rotulos=["MAE - SICOOB"], cadastro=cadastro)
    contas = A.ler_html(_ler(g.geral))
    assert "MAE - SICOOB" not in [c["nome"] for c in contas]
    alfa = _conta({"contas": contas}, "CONTA ALFA - SICOOB")
    [(_nome, _num, linhas)] = A.agrupar_por_numero([(alfa, "12345-6", "")])
    assert not any(e.get("aporte") for e in linhas)
    # pendência no banco de MESMO valor do aporte: não é absorvida
    banco = {"valor": 400.0, "detalhe": "CONTA GAMA", "observacao": None,
             "nomeTransacao": "Pagamento de Título", "pendencia": "p1"}
    assert A.SO_NO_BANCO in [li.situacao for li in A.confrontar(linhas, [banco])]


def test_agendamentos_ignora_entrada_marcada_aporte_mesmo_dentro_de_entries():
    from pagamentos_dia import agendamentos_sicoob as A
    conta = {"nome": "X", "entries": [
        {"centavos": 40000, "favorecido": "G", "descricao": "d", "aporte": True},
        {"centavos": 100, "favorecido": "L", "descricao": "d"}]}
    [(_n, _num, linhas)] = A.agrupar_por_numero([(conta, "1", "")])
    assert [e["centavos"] for e in linhas] == [100]


# --------------------------------------------------------------------- o modelo
def _funcao(nome):
    m = modelos_html.MODELO_GERAL
    i = m.index("function " + nome)
    return m[i:m.index("\n}\n", i)]


def test_contadores_dos_tres_niveis_nao_contam_o_aporte():
    assert "e.aporte" in _funcao("renderNiveis")


def test_modelo_copia_chave_valor_e_descricao_e_escapa_tudo():
    corpo = _funcao("linhaDoAporte")
    for classe in ("cp-dado", "cp-pix", "cp-valor", "cp-desc", "row-chk", "delbtn"):
        assert classe in corpo
    for campo in ("e.aviso_pix", "copia", "e.pix_montado", "e.tipo", "e.valor",
                  "e.favorecido", "e.para", "e.descricao"):
        assert f"esc({campo})" in corpo
    assert "data-nivel" not in corpo


def test_modelo_pede_aporte_com_copiar_mensagem_e_copiar_todas():
    corpo = _funcao("renderPedidos")
    assert "Copiar mensagem" in corpo and "pedTodas" in corpo
    for campo in ("p.titulo", "p.aviso", "p.de"):
        assert f"esc({campo})" in corpo
    assert "renderPedidos()" in modelos_html.MODELO_GERAL


def test_registro_diz_o_que_somou(tmp_path, cadastro):
    texto = "\n".join(_gravar(tmp_path, movimentos=[APORTE, TRANSF], cadastro=cadastro).registro())
    assert "pagamento na conta que manda" in texto and "R$ 400,10" in texto
    assert "[!]" not in texto


def test_frame_passa_rotulos_cadastro_e_respeita_conta_ignorada():
    fonte = (Path(__file__).resolve().parents[1] / "tela_do_dia" / "frame.py"
             ).read_text(encoding="utf-8")
    assert "rotulo_de=self._rotulo_que_cobre, rotulos=rotulos" in fonte
    assert "cadastro=cadastro" in fonte and "pix_contas.carregar()" in fonte
