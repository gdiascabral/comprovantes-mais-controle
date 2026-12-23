# -*- coding: utf-8 -*-
"""Ler e conciliar as pendentes no ERP. O ERP é um dublê com estado: a baixa só
existe se o pedido certo chegou. Ids e nomes fictícios."""
import datetime
import json

import pytest

from conciliacao_dia import pendentes_erp as e
from conciliacao_dia import pendentes_regras as p

DIA = "2026-12-22"
PIX = "PIX EMITIDO OUTRA IF"


def _sug(parc):
    return {"installmentId": parc, "paidId": None, "name": "Placas", "value": 95.0,
            "referenceDate": "2026-12-18T00:00:00", "plannedDate": f"{DIA}T00:00:00",
            "documentNumber": None, "participant": {"id": "f", "name": "LOJA ZETA"},
            "category": {"id": "c", "name": None}, "costCentreType": "WORK", "wireTransfer": False,
            "costCentreDetails": [{"work": {"id": "w", "name": "RUA 1 QD 2 LT 3"}, "value": 95.0}],
            "confirmedMatch": False}


def _item(*parcs):
    return {"transaction": {"fitId": "H", "type": "DEBIT", "date": f"{DIA}T00:00:00",
                            "amount": -95.0, "memo": PIX}, "possibleMatches": [_sug(x) for x in parcs]}


class Erp:
    """O que o Mais Controle guarda: linhas pendentes e parcelas."""

    def __init__(self, n=2, parcs=("a", "b"), so_com_o_outro_token=False):
        self.itens = [_item(*parcs) for _ in range(n)]
        self.parc = {x: {"plannedDate": f"{DIA}T00:00:00", "plannedValue": 95.0,
                         "pendingValue": 95.0, "paids": []} for x in parcs}
        self.envios, self.copias, self.outro = [], 0, so_com_o_outro_token
        self.ao_enviar = None
        self.overview = {"accountName": "ALFA", "costCentres": [{"work": {"name": "RUA 1 QD 2 LT 3"}}],
                         "description": "Placas"}
        self.vazio_ate_copiar = False

    def pedir(self, metodo, url, headers, corpo):
        if "/payable-installments/" in url:
            assert metodo == "GET"
            ident = url.split("/payable-installments/")[1]
            if ident.endswith("/overview"):
                return 200, json.loads(json.dumps(self.overview))
            return 200, json.loads(json.dumps(self.parc[ident]))
        assert url.startswith(e.OFX) and corpo["ouId"] == "OU"
        if self.outro and headers["authorization"] != "novo":
            return 403, None
        if url.endswith("/copy-file"):
            self.copias += 1
            self.vazio_ate_copiar = False
            return 200, None
        if "/ofx-transactions?" in url:
            assert metodo == "PATCH" and corpo["status"] == "NOT_IMPORTED"
            itens = [] if self.vazio_ate_copiar else self.itens
            pag, tam = (int(url.split(f"{c}=")[1].split("&")[0]) for c in ("currentPage", "pageSize"))
            return 200, {"totalFiltered": len(itens), "items": itens[(pag - 1) * tam:pag * tam]}
        assert url == f"{e.OFX}/import" and metodo == "POST"
        self.envios.append(corpo)
        if self.ao_enviar:
            r = self.ao_enviar(corpo)
            if r is not None:
                return r
        self.baixar(corpo)
        return 200, "registro-1"

    def baixar(self, corpo, **muda):
        alvo = next(m["installmentId"] for m in corpo["transactionDTO"]["possibleMatches"]
                    if m["confirmedMatch"])
        baixa = {"paidValue": 95.0, "payingDate": f"{DIA}T00:00:00", "account": {"id": "C"},
                 "transactionRegistry": {"origin": "OFX"}}
        self.parc[alvo].update(paids=[{**baixa, **muda}], pendingValue=0)
        self.itens.pop()


CAB = {"authorization": "legado", "organization-unit-id": "OU", "user-id": "U"}


def _acesso(erp):
    return e.Acesso(erp.pedir, dict(CAB), lambda: {"authorization": "novo"})


def _par(parc):
    return p.Par(DIA, -9500, PIX, "Pix enviado Loja Zeta", parc, "LOJA ZETA", "RUA 1 QD 2 LT 3",
                 "", "Placas", "x")


def _conciliar(erp, pares, tmp_path, **k):
    return e.conciliar(_acesso(erp), "C", pares, tmp_path, esperar=lambda s: None, conta_nome="ALFA", **k)


# ------------------------------------------------------------- leitura

def test_le_todas_as_paginas_e_os_titulos():
    erp = Erp(n=61)
    itens, titulos = e.ler_conta(_acesso(erp), "C")
    assert len(itens) == 61 and set(titulos) == {"a", "b"}
    assert titulos["a"]["overview"]["accountName"] == "ALFA" and erp.copias == 0


def test_vazia_abre_o_ultimo_ofx_uma_vez_como_o_botao_da_tela():
    erp = Erp()
    erp.vazio_ate_copiar = True
    assert len(e.ler_conta(_acesso(erp), "C")[0]) == 2 and erp.copias == 1


def test_403_tenta_uma_vez_com_o_outro_token():
    erp = Erp(so_com_o_outro_token=True)
    assert len(e.ler_conta(_acesso(erp), "C")[0]) == 2


def test_lista_incompleta_e_erro_e_nao_lista_menor():
    erp = Erp(n=3)
    ruim = lambda *a: (200, {"totalFiltered": 9, "items": erp.itens}) if "ofx-tr" in a[1] else erp.pedir(*a)  # noqa: E731
    with pytest.raises(e.ErpNaoRespondeu):
        e.ler_conta(e.Acesso(ruim, dict(CAB), lambda: {}), "C")


# ------------------------------------------------------------- gravação

def test_concilia_e_confere_cada_um(tmp_path):
    erp = Erp()
    res = _conciliar(erp, [_par("a"), _par("b")], tmp_path)
    assert [r.situacao for r in res] == [e.OK, e.OK] and len(erp.envios) == 2
    assert e.incertos(tmp_path) == set()


def test_titulo_que_ganhou_baixa_no_meio_e_pulado(tmp_path):
    erp = Erp()
    erp.parc["a"].update(paids=[{"id": "x"}], pendingValue=0)
    res = _conciliar(erp, [_par("a"), _par("b")], tmp_path)
    assert [r.situacao for r in res] == [e.PULADO, e.OK] and len(erp.envios) == 1


@pytest.mark.parametrize("resposta", [(500, None), (0, None), (504, "x")])
def test_sem_resposta_nao_repete_para_e_fica_incerto(tmp_path, resposta):
    erp = Erp()
    erp.ao_enviar = lambda corpo: resposta
    res = _conciliar(erp, [_par("a"), _par("b")], tmp_path)
    assert [r.situacao for r in res] == [e.INCERTO] and len(erp.envios) == 1
    assert e.incertos(tmp_path) == {"a"}


def test_sem_resposta_mas_a_baixa_esta_la_vale(tmp_path):
    erp = Erp(n=1, parcs=("a",))

    def grava_e_cai(corpo):
        erp.baixar(corpo)
        return 504, None
    erp.ao_enviar = grava_e_cai
    assert [r.situacao for r in _conciliar(erp, [_par("a")], tmp_path)] == [e.OK]
    assert e.incertos(tmp_path) == set()


def test_baixa_errada_para_a_conta(tmp_path):
    erp = Erp()

    def outro_dia(corpo):
        erp.baixar(corpo, payingDate="2026-12-23T00:00:00")
        return 200, "r"
    erp.ao_enviar = outro_dia
    res = _conciliar(erp, [_par("a"), _par("b")], tmp_path)
    assert [r.situacao for r in res] == [e.INCERTO] and len(erp.envios) == 1


@pytest.mark.parametrize("status", [400, 403, 422])
def test_recusa_do_erp_nao_e_incerto(tmp_path, status):
    erp = Erp()
    erp.ao_enviar = lambda corpo: (status, None)
    res = _conciliar(erp, [_par("a"), _par("b")], tmp_path)
    assert [r.situacao for r in res] == [e.FALHOU] and e.incertos(tmp_path) == set()


def test_403_no_envio_repete_so_com_o_outro_token(tmp_path):
    erp = Erp(n=1, parcs=("a",), so_com_o_outro_token=True)
    assert [r.situacao for r in _conciliar(erp, [_par("a")], tmp_path)] == [e.OK]
    assert len(erp.envios) == 1


def test_titulo_que_saiu_da_lista_nao_e_enviado(tmp_path):
    erp = Erp(n=0)
    res = _conciliar(erp, [_par("a")], tmp_path)
    assert res[0].situacao == e.PULADO and erp.envios == []


def test_parar_antes_do_proximo(tmp_path):
    erp = Erp()
    res = _conciliar(erp, [_par("a"), _par("b")], tmp_path, parar=lambda: bool(erp.envios))
    assert len(res) == 1 and len(erp.envios) == 1


def test_sem_registro_nada_e_enviado(tmp_path):
    (tmp_path / e.ARQUIVO).mkdir()              # não dá para escrever nele
    erp = Erp()
    with pytest.raises((OSError, e.RegistroIlegivel)):
        _conciliar(erp, [_par("a")], tmp_path)
    assert erp.envios == []


def test_registro_ilegivel_levanta(tmp_path):
    (tmp_path / e.ARQUIVO).write_text("{lixo\n", encoding="utf-8")
    with pytest.raises(e.RegistroIlegivel):
        e.incertos(tmp_path)


def test_registro_nao_guarda_nome_de_ninguem(tmp_path):
    _conciliar(Erp(), [_par("a")], tmp_path)
    assert "ZETA" not in (tmp_path / e.ARQUIVO).read_text(encoding="utf-8")


# ------------------------------------------------------------- arquivos

def test_acha_os_ofx_da_conta_e_os_html_do_dia(tmp_path):
    hoje = datetime.date.today()
    velho = tmp_path / "OFX" / f"{hoje - datetime.timedelta(days=2)} 09h04" / "para o ERP"
    velho.mkdir(parents=True)
    (velho / "inter E.ofx").write_text("x", encoding="utf-8")
    ofx = tmp_path / "OFX" / f"{hoje} 09h04" / "para o ERP"
    ofx.mkdir(parents=True)
    (ofx / "sicoob C.ofx").write_bytes("<MEMO>AÇÃO".encode("cp1252"))
    (ofx / "sicoob D.ofx").write_text("outra", encoding="utf-8")
    (tmp_path / "pagamentos_2026-12-22_a_2026-12-22.html").write_text("geral", encoding="utf-8")
    (tmp_path / "pagamentos_pf_2026-12-22_a_2026-12-22.html").write_text("pf", encoding="utf-8")
    assert e.textos_ofx(tmp_path / "OFX", "C") == ["<MEMO>AÇÃO"]
    assert e.textos_html(tmp_path) == ["geral"]
    assert e.contas_com_ofx(tmp_path / "OFX") == {"C", "D"}


# --------------------------------------- revisão de dinheiro de 23/12/2026

def test_chrome_que_cai_no_envio_fica_incerto_e_o_segundo_clique_nao_repete(tmp_path):
    erp = Erp()

    def cai(corpo):
        raise RuntimeError("Target closed")
    erp.ao_enviar = cai

    def esperar(ms):
        raise RuntimeError("Target closed")
    r = e.conciliar(_acesso(erp), "C", [_par("a")], tmp_path, esperar=esperar, conta_nome="ALFA")
    assert [x.situacao for x in r] == [e.INCERTO]
    erp.ao_enviar = None
    r = _conciliar(erp, [_par("a")], tmp_path)
    assert [x.situacao for x in r] == [e.PULADO] and len(erp.envios) == 1


@pytest.mark.parametrize("status", [0, 403, 500])
def test_abrir_o_ultimo_ofx_que_falha_e_erro_e_nao_nada_pendente(status):
    erp = Erp(n=0)
    pedir = lambda *a: (status, None) if a[1].endswith("/copy-file") else erp.pedir(*a)  # noqa: E731
    with pytest.raises(e.ErpNaoRespondeu):
        e.ler_conta(e.Acesso(pedir, dict(CAB), lambda: {}), "C")


def test_titulo_que_mudou_de_conta_com_a_lista_aberta_nao_e_enviado(tmp_path):
    erp = Erp()
    r = e.conciliar(_acesso(erp), "C", [_par("a")], tmp_path, esperar=lambda s: None,
                    conta_nome="BETA")
    assert [x.situacao for x in r] == [e.PULADO] and erp.envios == []


def test_acento_estragado_pelo_erp_nao_faz_pular(tmp_path):
    import dataclasses
    erp = Erp()
    for it in erp.itens:
        it["transaction"]["memo"] = "D\ufffdB.TIT.COMPE"
    par = dataclasses.replace(_par("a"), memo="DÉB.TIT.COMPE")
    assert [x.situacao for x in _conciliar(erp, [par], tmp_path)] == [e.OK]


def test_baixa_em_outra_conta_diz_isso(tmp_path):
    erp = Erp()
    erp.ao_enviar = lambda c: erp.baixar(c, account={"id": "OUTRA"}) or (200, "r")
    r = _conciliar(erp, [_par("a"), _par("b")], tmp_path)
    assert [x.situacao for x in r] == [e.INCERTO] and "OUTRA CONTA" in r[0].motivo


def test_o_titulo_e_a_ultima_leitura_antes_do_envio(tmp_path):
    erp, ordem = Erp(), []

    def pedir(metodo, url, h, c):
        ordem.append("lista" if "/ofx-transactions?" in url else
                     "envio" if url.endswith("/import") else "titulo")
        return erp.pedir(metodo, url, h, c)
    e.conciliar(e.Acesso(pedir, dict(CAB), lambda: {}), "C", [_par("a")], tmp_path,
                esperar=lambda s: None, conta_nome="ALFA")
    assert ordem[ordem.index("envio") - 1] == "titulo"


def test_pago_no_banco_e_aberto_no_erp_e_lido_pelo_html():
    erp = Erp()
    assert set(e.ler_parcelas(_acesso(erp), ["a", "b"])) == {"a", "b"}


def _erp_parcelado():
    erp = Erp(n=1, parcs=("a",))
    erp.itens[0]["possibleMatches"][0]["costCentreDetails"][0]["value"] = 190.0
    erp.overview.update(numberOfFinancingInstallments=2, costCentres=[
        {"work": {"id": "w", "name": "RUA 1 QD 2 LT 3"}, "value": 190.0}])
    return erp


def test_parcelado_e_conciliado_e_o_titulo_fica_como_estava(tmp_path):
    erp = _erp_parcelado()
    r = _conciliar(erp, [_par("a")], tmp_path)
    assert [x.situacao for x in r] == [e.OK] and len(erp.envios) == 1


def test_parcelado_cujo_centro_de_custo_mudou_na_baixa_e_acusado(tmp_path):
    erp = _erp_parcelado()

    def estraga(corpo):
        erp.overview["costCentres"][0]["value"] = 95.0
    erp.ao_enviar = estraga
    r = _conciliar(erp, [_par("a")], tmp_path)
    assert r[0].situacao == e.INCERTO and "centro de custo" in r[0].motivo


def test_parcelado_cujo_titulo_nao_se_rele_depois_da_baixa_e_acusado(tmp_path):
    erp = _erp_parcelado()
    erp.ao_enviar = lambda corpo: erp.overview.clear()
    r = _conciliar(erp, [_par("a")], tmp_path)
    assert r[0].situacao == e.INCERTO


def test_parcelado_com_a_linha_do_rateio_dobrada_na_baixa_e_acusado(tmp_path):
    erp = _erp_parcelado()
    erp.ao_enviar = lambda corpo: erp.overview["costCentres"].append(erp.overview["costCentres"][0])
    assert _conciliar(erp, [_par("a")], tmp_path)[0].situacao == e.INCERTO


def test_parcelado_que_soma_a_parcela_tambem_e_conferido_depois(tmp_path):
    erp = _erp_parcelado()
    erp.itens[0]["possibleMatches"][0]["costCentreDetails"][0]["value"] = 95.0

    def estraga(corpo):
        erp.overview["costCentres"][0]["value"] = 95.0
    erp.ao_enviar = estraga
    assert _conciliar(erp, [_par("a")], tmp_path)[0].situacao == e.INCERTO


@pytest.mark.parametrize("falhas, esperado", [(1, "ok"), (99, "incerto")])
def test_navegador_que_cai_na_releitura_nao_perde_o_resultado(tmp_path, falhas, esperado):
    erp, resta = _erp_parcelado(), [falhas]
    pedir = erp.pedir

    def cai(metodo, url, headers, corpo):
        if url.endswith("/overview") and erp.envios and resta[0]:
            resta[0] -= 1
            raise RuntimeError("a página fechou")
        return pedir(metodo, url, headers, corpo)
    erp.pedir = cai
    r = _conciliar(erp, [_par("a")], tmp_path)
    assert [x.situacao for x in r] == [e.OK if esperado == "ok" else e.INCERTO]
