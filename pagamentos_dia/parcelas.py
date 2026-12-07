# -*- coding: utf-8 -*-
"""Qual parcela do título a linha paga (spec de 19/11/2026, parte 2).

A lista de a pagar traz o total de parcelas (`numberOfFinancingInstallments`)
e não o número. O número sai do título inteiro (`trade-payables/<id>`, lido
por `leitura_do_dia.ler_titulos_no_erp`), pela posição da parcela em
`installments`. Medido em 19/11/2026: cerca de 2% dos lançamentos de seis
meses são de título com mais de uma parcela.

Formato de `installments` medido na Tarefa 1 do plano de 19/11/2026:
medido em 20/11/2026 nas respostas de `trade-payables/<id>` guardadas
em backups de 30/10 a 16/11 (o Chrome do app não deixou a sonda ao vivo
conectar, com uma aba do ERP travada): (1) o `id` de cada item de
`installments` é o mesmo `id` do lançamento na lista de a pagar (5 de 5
títulos conferidos contra as listas); (2) a ordem vem em `order`,
começando em 0; (3) cada parcela traz também `plannedDate` e `comment`.
Nenhum dos backups era de título com mais de uma parcela: a ordem entre
parcelas ainda não foi vista ao vivo, e por isso a data fica de reserva.

Falha fechada: título que não leu ou parcela que não se acha fica com
`numero` None, e `nivel.nivel_da_linha` põe a linha em "Não li".
"""
from __future__ import annotations

from . import relatorio

#: Campo de ordem da parcela no título, na ordem em que se tenta. Sem nenhum,
#: vale a data. Conferido na Tarefa 1 (o medido vai primeiro).
CAMPOS_DE_ORDEM = ("order", "installmentOrder", "number")


def total_do_item(item: dict) -> int:
    try:
        return int((item or {}).get("numberOfFinancingInstallments") or 0)
    except (TypeError, ValueError):
        return 0


def titulos_parcelados(itens) -> list[str]:
    return sorted({str(i.get("tradePayableId")) for i in itens or ()
                   if i.get("tradePayableId") and total_do_item(i) > 1})


def _ordem(p: dict):
    for campo in CAMPOS_DE_ORDEM:
        v = p.get(campo)
        if isinstance(v, int) or (isinstance(v, str) and v.isdigit()):
            return (0, int(v), "")
    return (1, 0, str(p.get("plannedDate") or p.get("dueDate") or ""))


def posicao(titulo, id_parcela) -> int | None:
    lista = [p for p in ((titulo or {}).get("installments") or []) if isinstance(p, dict)]
    for k, p in enumerate(sorted(lista, key=_ordem), 1):
        if str(p.get("id")) == str(id_parcela):
            return k
    return None


def anotar(resultado, selecionados, parcelas_erp, overviews, datas_autorizacao=None):
    """Põe `parcela` (só título de mais de uma) e `obs_parcela` (o comentário
    do detalhe da parcela) nos registros, pelo id do lançamento. Linha
    dividida em N boletos (`parte`) é do mesmo lançamento: herda o que o
    lançamento tem, e um título de uma parcela não vira "parcela k de N".

    Em título parcelado põe também `parcela["autorizacao_vale"]`
    (`autorizacao_vale`), com os dias em que subiu cada autorização do título
    em `datas_autorizacao` (`{tradePayableId: [date]}`)."""
    por_id = {str(i.get("id")): i for i in selecionados or () if i.get("id")}
    for regs in (getattr(resultado, "contas", None) or {}).values():
        for r in regs:
            item = por_id.get(str(r.get("id") or "").split("#")[0])
            if item is None:
                continue
            obs = relatorio.observacao_relevante(
                relatorio.comentario_do((overviews or {}).get(str(item.get("id")))),
                r.get("linha_da_guia") or r.get("dados") or "")
            if obs:
                r["obs_parcela"] = obs
            total = total_do_item(item)
            if total > 1:
                titulo = (parcelas_erp or {}).get(str(item.get("tradePayableId")))
                tpid = str(item.get("tradePayableId"))
                r["parcela"] = {"numero": posicao(titulo, item.get("id")) if titulo else None,
                                "total": total,
                                "autorizacao_vale": bool(titulo) and autorizacao_vale(
                                    titulo, item.get("id"), total,
                                    (datas_autorizacao or {}).get(tpid) or ())}
    return resultado


# --------------------------------------------------------------------------
# A autorização de pagamento anexada ao título (dono, 04/12/2026)
# --------------------------------------------------------------------------
def _num(p: dict, campo: str):
    """O número do campo, ou None quando falta ou não é número (falha fechada:
    campo ausente nunca vale zero)."""
    v = p.get(campo)
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _paga_por_inteiro(p: dict) -> bool:
    """Baixa de verdade, do valor da parcela: `paid`, nada pendente e o pago
    igual ao previsto ao centavo. "Marcada como paga" sem baixa não conta, e
    pago MAIOR que o previsto (o título inteiro baixado numa parcela) também
    não."""
    pendente, pago, previsto = (_num(p, "pendingValue"), _num(p, "sumOfPaidValues"),
                                _num(p, "plannedValue"))
    return (p.get("paid") is True and not p.get("markedAsPaid")
            and pendente is not None and abs(pendente) < 0.005
            and pago is not None and previsto is not None and previsto > 0
            and abs(pago - previsto) < 0.005)


def _sem_pagamento(p: dict) -> bool:
    """Nenhuma baixa: nem `paid`, nem valor pago, nem item em `paids` — a
    baixa de R$ 0,00 deixa `paid` False e o pago zerado (revisão de dinheiro,
    07/12/2026; `baixa_pelo_arquivo` já olha `paids`)."""
    pago = _num(p, "sumOfPaidValues")
    return (p.get("paid") is False and not p.get("markedAsPaid")
            and pago is not None and abs(pago) < 0.005 and not p.get("paids"))


def _dia_em_texto(valor):
    """A data só quando vem em TEXTO (ISO ou dd/mm/aaaa). Número (epoch) vira
    desconhecido: `para_data` o converte no fuso da máquina, e meia-noite UTC
    cai no dia anterior — a autorização do mesmo dia pareceria nova (revisão
    de dinheiro, 07/12/2026)."""
    return relatorio.para_data(valor) if isinstance(valor, str) else None


def autorizacao_vale(titulo, id_parcela, total: int, datas_autorizacao=()) -> bool:
    """A autorização anexada ao título cobre ESTA parcela? (dono, 04/12/2026)

    A autorização fica no título, não na parcela: sem regra, a mesma folha
    pagaria todas. Cobre:
    - a PRIMEIRA parcela a vencer, enquanto nenhuma do título foi paga;
    - a parcela seguinte só com autorização NOVA. `datas_autorizacao` são os
      dias em que cada arquivo de autorização do título subiu; a k-ésima
      parcela pede pelo menos k arquivos e um deles DEPOIS do pagamento da
      anterior. Só a data não basta: a da baixa é digitada (pode ser a do
      vencimento, antes do pagamento real) e a folha da 1ª anexada depois de
      paga, "para registro", pareceria nova (revisão de dinheiro, 07/12/2026).
      Fica o caso da MESMA folha anexada de novo, que conta como nova.

    Falha fechada (revisão de dinheiro de 27/11/2026): a lista tem as `total`
    parcelas; ordem e vencimento concordam (vencimento estritamente menor que
    o de toda parcela seguinte); as anteriores pagas por inteiro
    (`_paga_por_inteiro`), esta e as seguintes sem pagamento nenhum
    (`_sem_pagamento`); campo ou data que falta segura."""
    lista = [p for p in ((titulo or {}).get("installments") or []) if isinstance(p, dict)]
    if total < 2 or len(lista) != total:
        return False
    lista = sorted(lista, key=_ordem)
    achados = [k for k, p in enumerate(lista) if str(p.get("id")) == str(id_parcela)]
    if len(achados) != 1:
        return False
    k = achados[0]
    antes, esta, depois = lista[:k], lista[k], lista[k + 1:]
    venc = relatorio.para_data(esta.get("plannedDate"))
    if venc is None or not _sem_pagamento(esta):
        return False
    for p in depois:
        vp = relatorio.para_data(p.get("plannedDate"))
        if vp is None or vp <= venc or not _sem_pagamento(p):
            return False
    if not antes:
        return True
    if not all(_paga_por_inteiro(p) for p in antes):
        return False
    pagos_em = [_dia_em_texto(p.get("dateOfPayment")) for p in antes]
    datas = [d for d in (datas_autorizacao or ()) if d is not None]
    if any(d is None for d in pagos_em) or len(datas) < k + 1:
        return False
    return any(d > max(pagos_em) for d in datas)
