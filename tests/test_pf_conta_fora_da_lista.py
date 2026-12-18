"""Aba PF: título de conta PESSOA FISICA ou MOURA DANTAS que NÃO está na lista
de contas entra, marcado — nunca some calado (dono, 17/12/2026).

Caso real: a conta bancária existe no ERP e está ativa, mas o usuário do app
está nos "usuários bloqueados" dela. A lista de contas não a traz, então ela
não aparece para marcar; a lista de contas a pagar traz os títulos dela, e a
leitura os descartava antes da apuração, sem motivo e sem aviso.
Lançamentos fictícios, no formato de tests/test_leitura_do_dia.py."""
from datetime import date

from pagamentos_dia import html_pf
from pagamentos_dia import leitura_do_dia as ld

from test_leitura_do_dia import LEITORES, ApiFalsa, _anexo, _lanc, _sem_cadastro, _sem_nuvem

DIA = date(2026, 10, 21)
PF = "PESSOA FISICA - CONTA MODELO"
MD_LISTA = "MOURA DANTAS EMPREENDIMENTOS BANCO A - 11111-1"
MD_FORA = "MOURA DANTAS BANCO B 22222"
DESMARCADA = "MOURA DANTAS EMPREENDIMENTOS BANCO C - 33333-3"
PJ = "EMPRESA QUALQUER - BANCO D"


def _ler(api, **k):
    return ld.ler_pagamentos(api, DIA, DIA, abrir_historico=_sem_nuvem,
                             carregar_mapas=_sem_cadastro, **LEITORES, **k)


def _ids(leitura):
    return sorted(str(r["id"]) for regs in leitura.resultado.contas.values() for r in regs)


def _dia():
    return [_lanc("L1", conta=PF), _lanc("L2", conta=MD_FORA),
            _lanc("L3", conta=DESMARCADA), _lanc("L4", conta=PJ)]


def _anexos():
    return {f"T-L{n}": [_anexo(f"nota 123{n}")] for n in range(1, 5)}


def test_conta_da_aba_fora_da_lista_entra_e_avisa():
    api = ApiFalsa(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF, MD_LISTA],
                   contas_conhecidas=[PF, MD_LISTA, DESMARCADA])
    assert _ids(leitura) == ["L1", "L2"]
    assert leitura.contas_fora_da_lista == [MD_FORA]
    assert any(MD_FORA in a and "fora da lista" in a for a in leitura.avisos)


def test_conta_desmarcada_pelo_dono_continua_de_fora():
    api = ApiFalsa(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF], contas_conhecidas=[PF, MD_LISTA, DESMARCADA])
    assert "L3" not in _ids(leitura)


def test_conta_que_nao_e_pf_nem_moura_nao_entra():
    api = ApiFalsa(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF], contas_conhecidas=[PF, MD_LISTA, DESMARCADA])
    assert "L4" not in _ids(leitura)


def test_sem_contas_conhecidas_nada_muda():
    api = ApiFalsa(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF])
    assert _ids(leitura) == ["L1"] and leitura.contas_fora_da_lista == []


def test_conta_fora_da_lista_so_paga_nao_entra_nem_avisa():
    dia = [_lanc("L1", conta=PF), _lanc("L2", conta=MD_FORA, paid=True, sumOfPaidValues=100.0)]
    api = ApiFalsa(dia, anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF], contas_conhecidas=[PF])
    assert leitura.contas_fora_da_lista == [] and not any(MD_FORA in a for a in leitura.avisos)


def test_o_html_marca_a_linha_da_conta_fora_da_lista(tmp_path):
    api = ApiFalsa(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF], contas_conhecidas=[PF, DESMARCADA])
    g = html_pf.gravar(leitura.resultado, leitura.lancamentos, tmp_path, DIA, DIA,
                       regras_pf=html_pf.RegrasPF(), contas_lidas=[PF],
                       contas_fora_da_lista=leitura.contas_fora_da_lista)
    texto = g.caminho.read_text(encoding="utf-8")
    assert "CONTA FORA DA LISTA" in texto
    assert MD_FORA in texto


class ApiSemDetalheDaContaFora(ApiFalsa):
    """O ERP recusa o detalhe do título da conta bloqueada (e o
    `listar_overviews` real descarta a falha calado)."""

    def listar_overviews(self, ids, **k):
        return {i: v for i, v in super().listar_overviews(ids, **k).items() if i != "L2"}


def test_sem_o_detalhe_o_titulo_da_conta_fora_e_nao_lido():
    api = ApiSemDetalheDaContaFora(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF], contas_conhecidas=[PF, DESMARCADA])
    assert "T-L2" in leitura.entradas.titulos_nao_lidos
    assert "T-L1" not in leitura.entradas.titulos_nao_lidos


# 18/12/2026: a conta bloqueada que o dono pôs na lista ("junto com as outras").

def test_conta_bloqueada_adotada_entra_sem_o_alerta():
    api = ApiFalsa(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF, MD_FORA],
                   contas_conhecidas=[PF, MD_FORA, DESMARCADA], contas_bloqueadas=[MD_FORA])
    assert "L2" in _ids(leitura)
    assert leitura.contas_fora_da_lista == []


def test_sem_o_detalhe_o_titulo_da_conta_bloqueada_adotada_e_nao_lido():
    api = ApiSemDetalheDaContaFora(_dia(), anexos=_anexos())
    leitura = _ler(api, contas_escolhidas=[PF, MD_FORA],
                   contas_conhecidas=[PF, MD_FORA, DESMARCADA], contas_bloqueadas=[MD_FORA])
    assert "T-L2" in leitura.entradas.titulos_nao_lidos
    assert "T-L1" not in leitura.entradas.titulos_nao_lidos
