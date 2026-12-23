# -*- coding: utf-8 -*-
"""Que título do ERP cada linha das "Conciliações Pendentes" paga. Puro.

O ERP mostra a linha do OFX só com data, valor e o histórico do banco ("PIX
EMITIDO OUTRA IF") e sugere todo título de mesmo valor, de qualquer conta e
vencimento. O que diz QUAL é o título está em outros dois lugares:

- o **NAME do próprio OFX** (o ERP não o mostra): no débito de convênio e no
  boleto é a descrição digitada no banco, cortada em 32 letras; no Pix, só o
  nome de quem recebeu;
- o **HTML dos pagamentos do dia**: id da parcela, descrição e quem recebe.
  Ele diz o que se quis pagar; a marca PAGO dele não prova nada e não é lida.

**Linhas de mesma data, valor e histórico são a mesma coisa para o ERP.** O
que tem de estar certo é o CONJUNTO de títulos do grupo, então o par só sai
quando há exatamente tantos títulos quantas linhas. Sobrou título ou linha:
ninguém escolhe, o grupo vai para as sobras com o motivo.

Travas (Gustavo, 23/12/2026): mesma conta, vencimento = dia do banco, valor
igual, um centro de custo, sem baixa, contrato e medição conferindo. Só
pagamento; entrada nunca foi provada por esta rota. Dado que não veio NEGA.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import util
from pagamentos_dia import agendamentos_sicoob as ag
from pagamentos_dia.relatorio import contrato_e_medicao

from . import importados

#: Onde o Sicoob corta o NAME do OFX (medido em 23/12/2026).
CORTE_DO_NAME = 32


class FormatoNaoPrevisto(ValueError):
    """A sugestão do ERP tem algo que o teste ao vivo não provou."""


@dataclass(frozen=True)
class LinhaOfx:
    dia: str            # AAAA-MM-DD
    centavos: int       # negativo = saída
    memo: str
    nome: str


@dataclass(frozen=True)
class Par:
    dia: str
    centavos: int
    memo: str
    banco: str          # o NAME da linha do OFX
    parcela: str        # installmentId
    favorecido: str
    centro_de_custo: str
    documento: str
    descricao: str      # a do HTML, ou a do lançamento
    prova: str
    certo: bool = True  # False = a tela mostra desmarcado


@dataclass(frozen=True)
class Sobra:
    dia: str
    centavos: int
    memo: str
    banco: str
    motivo: str


# --------------------------------------------------------------- leituras

def centavos(valor) -> int | None:
    try:
        return int((Decimal(str(valor)) * 100).to_integral_value())
    except (InvalidOperation, ValueError, TypeError):
        return None


def _norm(texto) -> str:
    limpo = util.sem_acento(str(texto or "")).upper()
    return " ".join(re.findall(r"[A-Z0-9]+", limpo))


def linhas_do_ofx(textos) -> list[LinhaOfx]:
    """Os lançamentos dos OFX, cada um uma vez (a mesma chave do registro do
    que foi importado: períodos se sobrepõem de um dia para o outro)."""
    vistas, saida = set(), []
    for texto in textos:
        blocos = importados._RE_BLOCO.findall(texto or "")
        for chave, bloco in zip(importados.chaves(texto), blocos):
            d = importados._campo(bloco, "DTPOSTED")
            valor = centavos(importados._campo(bloco, "TRNAMT").replace(",", "."))
            if chave in vistas or valor is None or len(d) < 8:
                continue
            vistas.add(chave)
            saida.append(LinhaOfx(f"{d[:4]}-{d[4:6]}-{d[6:8]}", valor,
                                  importados._campo(bloco, "MEMO"),
                                  importados._campo(bloco, "NAME")))
    return saida


def descricoes_do_html(textos) -> dict[str, dict]:
    """{id da parcela: {"descricao", "favorecido"}}. O primeiro texto manda;
    HTML de outro formato é pulado."""
    saida: dict[str, dict] = {}
    for texto in textos:
        try:
            contas = ag.ler_html(texto)
        except ValueError:
            continue
        for conta in contas:
            for e in conta.get("entries") or []:
                parc = str(e.get("id") or "").split("#")[0]
                if parc:
                    saida.setdefault(parc, {"descricao": str(e.get("descricao") or ""),
                                            "favorecido": str(e.get("favorecido") or "")})
    return saida


# ------------------------------------------------------------ as travas

def _ficha(sugestao: dict, titulo: dict | None) -> dict | None:
    """O título como ele está AGORA; None se faltou qualquer dado de trava."""
    parc = (titulo or {}).get("parcela") or {}
    ov = (titulo or {}).get("overview") or {}
    cc = [str((c.get("work") or {}).get("name") or "") for c in ov.get("costCentres") or []]
    if not (parc.get("plannedDate") and ov.get("accountName") and cc
            and isinstance(parc.get("paids"), list)
            and centavos(parc.get("plannedValue")) is not None
            and centavos(parc.get("pendingValue")) is not None):
        return None
    desc = str(ov.get("description") or "").strip()
    return {"parcela": sugestao["installmentId"], "vence": str(parc["plannedDate"])[:10],
            "valor": centavos(parc["plannedValue"]), "aberto": centavos(parc["pendingValue"]),
            "baixas": len(parc["paids"]), "conta": ov["accountName"], "cc": cc, "desc": desc,
            "doc": str(sugestao.get("documentNumber") or "").strip(),
            "oc": str((ov.get("purchaseOrder") or {}).get("number") or "").strip(),
            "fav": str((sugestao.get("participant") or {}).get("name") or "").strip()}


def _br(dia: str) -> str:
    return "/".join(reversed(dia.split("-")))


def _trava(f: dict, dia: str, valor: int, conta: str, incertos) -> str:
    if f["parcela"] in incertos:
        return "título com envio anterior sem confirmação: confira no ERP"
    if util.norm_espaco(f["conta"]) != util.norm_espaco(conta):
        return "título de outra conta"
    if f["baixas"] or f["aberto"] != f["valor"]:
        return "título já tem baixa"
    if f["valor"] != abs(valor):
        return "valor do título é outro"
    if f["vence"] != dia:
        return f"título vence em {_br(f['vence'])}"
    if len(f["cc"]) != 1:
        return "título com mais de um centro de custo"
    return ""


# ------------------------------------------------- a linha é deste título?

def _nome_do_pix(nome: str) -> str:
    return re.sub(r"^\s*pix\s+(enviado|emitido)\s*:?\s*", "", nome or "", flags=re.I).strip()


def _mesma_pessoa(nome: str, favorecidos) -> bool:
    limpo = _nome_do_pix(nome)
    cortado = len(nome) >= CORTE_DO_NAME
    for fav in favorecidos:
        fav = ag.nome_de_quem_recebe(fav)
        if not limpo or not fav:
            continue
        if ag.pontos_do_nome({"favorecido": fav}, {"detalhe": limpo}):
            return True
        if (ag._palavras(limpo) & ag._palavras(fav)) - ag.GENERICAS:
            return True
        if cortado and len(_norm(limpo)) >= 10 and _norm(fav).startswith(_norm(limpo)):
            return True
    return False


def _pela_descricao(nome: str, f: dict, do_html: str) -> bool:
    """O NAME é a descrição digitada DESTE título? Inteira, ou o começo dela
    quando chegou ao tamanho em que o banco corta."""
    banco, cortado = _norm(nome), len(nome) >= CORTE_DO_NAME - 1
    if len(banco) < 8 or not re.search(r"\d", banco):
        return False
    html = _norm(do_html)
    if html and (banco == html or (cortado and html.startswith(banco))):
        return True
    cc = _norm(f["cc"][0])
    if not cc or not banco.startswith(cc + " "):
        return False
    resto = banco[len(cc):].split()

    def igual(lido, certo, ultimo):
        return bool(certo) and (lido == certo or (ultimo and cortado and certo.startswith(lido)))

    texto = _norm(f"{f['desc']} {f['fav']}").split()
    medicao = contrato_e_medicao(f["desc"])
    provou, i = False, 0
    while i < len(resto):
        t, fim = resto[i], len(resto) - 1
        if t == "C" and i + 3 <= fim and resto[i + 2] == "M":
            if not medicao or resto[i + 1] != medicao[0] or not igual(
                    resto[i + 3], medicao[1], i + 3 == fim):
                return False
            provou, i = True, i + 4
        elif t in ("OC", "NF") and i < fim:
            if not igual(resto[i + 1], _norm(f["oc"] if t == "OC" else f["doc"]), i + 1 == fim):
                return False
            provou, i = True, i + 2
        else:
            if igual(t, _norm(f["doc"]), i == fim):
                provou = True
            elif not any(igual(t, x, i == fim) for x in texto):
                return False
            i += 1
    return provou


# --------------------------------------------------------------- os pares

def _par(f, linha: LinhaOfx, html, prova, certo=True) -> Par:
    return Par(linha.dia, linha.centavos, linha.memo, linha.nome, f["parcela"], f["fav"],
               f["cc"][0], f["doc"] or (f"OC {f['oc']}" if f["oc"] else ""),
               (html.get(f["parcela"]) or {}).get("descricao") or f["desc"], prova, certo)


def _casar_grupo(n: int, linhas, fichas, html):
    """(pares, "") ou ([], motivo) para `n` pendentes iguais no ERP."""
    if len(linhas) < n:
        return [], "não achei esta linha nos OFX guardados pelo app"

    def desc(f):
        return (html.get(f["parcela"]) or {}).get("descricao", "")

    fortes = {i: [f for f in fichas if _pela_descricao(ln.nome, f, desc(f))]
              for i, ln in enumerate(linhas)}
    donos = [f["parcela"] for fs in fortes.values() for f in fs]
    pares, usadas = [], set()
    for i, fs in fortes.items():
        if len(fs) == 1 and donos.count(fs[0]["parcela"]) == 1:
            pares.append(_par(fs[0], linhas[i], html, "descrição digitada no banco"))
            usadas.add(i)
    if len(pares) == n:
        return pares, ""
    if len(pares) > n:
        return [], "há mais títulos do que linhas pendentes"
    if any(len(fs) > 1 for fs in fortes.values()):
        return [], "mais de um título com a mesma descrição"

    presos = {p.parcela for p in pares}
    resto = [f for f in fichas if f["parcela"] not in presos]

    def recebe(f):
        return (f["fav"], (html.get(f["parcela"]) or {}).get("favorecido", ""))

    com_nome = [i for i, ln in enumerate(linhas) if i not in usadas
                and any(_mesma_pessoa(ln.nome, recebe(f)) for f in resto)]
    if not com_nome:
        return pares, "quem recebeu no banco não é o fornecedor do título"
    if len(linhas) > n and len(com_nome) != len(linhas):
        # Parte das linhas iguais já foi conciliada e não se sabe quais.
        return [], "há linha igual já conciliada; não dá para saber qual falta"
    # Por pessoa: o mesmo nome no banco é um subgrupo.
    motivo = ""
    por_nome: dict[str, list[int]] = {}
    for i in com_nome:
        por_nome.setdefault(_norm(linhas[i].nome), []).append(i)
    for indices in por_nome.values():
        dela = [f for f in resto if _mesma_pessoa(linhas[indices[0]].nome, recebe(f))]
        vagas = min(len(indices), n)
        certo, prova = True, "quem recebeu, conta, valor e vencimento"
        if len(dela) > vagas:
            no_html = [f for f in dela if f["parcela"] in html]
            if len(no_html) == vagas:
                dela, certo = no_html, False
                prova = "só o HTML do dia separa dos outros títulos iguais"
        if len(dela) != vagas or any(f["parcela"] in presos for f in dela):
            motivo = f"{len(dela)} títulos possíveis para {vagas} linha(s) do banco"
            continue
        presos.update(f["parcela"] for f in dela)
        pares += [_par(f, linhas[i], html, prova, certo) for f, i in zip(dela, indices)]
    if len(pares) > n:
        return [], "há mais títulos do que linhas pendentes"
    return pares, "" if len(pares) == n else (
        motivo or "quem recebeu no banco não é o fornecedor do título")


def montar(itens, titulos: dict, linhas_ofx, html: dict, conta: str,
           incertos=()) -> tuple[list[Par], list[Sobra]]:
    """Os pares e as sobras de UMA conta. `titulos`: {parcela: {"parcela",
    "overview"}} lidos agora; `conta`: o nome dela no ERP."""
    grupos: dict[tuple, list] = {}
    for it in itens:
        t = it["transaction"]
        chave = (str(t["date"])[:10], centavos(t["amount"]), _norm(t.get("memo")))
        grupos.setdefault(chave, []).append(it)
    candidatos: list[tuple] = []
    for (dia, valor, memo), do_grupo in grupos.items():
        linhas = [ln for ln in linhas_ofx
                  if (ln.dia, ln.centavos, _norm(ln.memo)) == (dia, valor, memo)]
        pares, motivo = [], ""
        if valor is None or valor >= 0:
            motivo = "entrada: concilie na tela do Mais Controle"
        else:
            sugestoes = {m["installmentId"]: m for it in do_grupo
                         for m in it.get("possibleMatches") or [] if m.get("installmentId")}
            fichas, recusas = [], []
            for parc, m in sugestoes.items():
                f = _ficha(m, titulos.get(parc))
                r = _trava(f, dia, valor, conta, incertos) if f else (
                    "não consegui ler o título no ERP")
                (recusas.append(r) if r else fichas.append(f))
            if any("ler o título" in r for r in recusas):
                motivo = "não consegui ler o título no ERP"
            elif fichas:
                pares, motivo = _casar_grupo(len(do_grupo), linhas, fichas, html)
            else:
                proprias = [r for r in recusas if r != "título de outra conta"]
                motivo = (proprias or recusas or ["o ERP não sugere nenhum título"])[0]
        candidatos.append((dia, valor, do_grupo, linhas, pares, motivo))
    vezes = [x.parcela for c in candidatos for x in c[4]]
    pares_ok, sobras = [], []
    for dia, valor, do_grupo, linhas, pares, motivo in candidatos:
        if any(vezes.count(x.parcela) > 1 for x in pares):
            pares, motivo = [], "o mesmo título serve para mais de uma linha"
        pares_ok += pares
        nomes = [ln.nome for ln in linhas]
        for x in pares:
            nomes.remove(x.banco)
        for k in range(len(do_grupo) - len(pares)):
            sobras.append(Sobra(dia, valor or 0, str(do_grupo[0]["transaction"].get("memo") or ""),
                                nomes[k] if k < len(nomes) else "", motivo))
    return pares_ok, sobras


# --------------------------------------------------------------- o pedido

def corpo_do_pedido(item: dict, parcela: str, *, ou: str, conta_id: str, usuario: str) -> dict:
    """O que a tela manda no "Conciliar" (POST /import), lido do código dela e
    de uma conciliação feita à mão em 23/12/2026. O que o teste não provou
    (transferência, natureza, título com baixa) é recusado."""
    dto = copy.deepcopy(item)
    m = next((x for x in dto["possibleMatches"] if x.get("installmentId") == parcela), None)
    if m is None:
        raise FormatoNaoPrevisto("o ERP deixou de sugerir este título")
    centros = [c for c in m.get("costCentreDetails") or [] if (c.get("work") or {}).get("id")]
    if (m.get("paidId") or m.get("receiptId") or m.get("accountExchangeId") or m.get("wireTransfer")
            or m.get("work") or (m.get("nature") or {}).get("id") or len(centros) != 1):
        raise FormatoNaoPrevisto("a sugestão do ERP veio num formato ainda não testado")
    m["confirmedMatch"] = True
    t = item["transaction"]
    cm = {"value": t["amount"], "referenceDate": m.get("referenceDate") or t["date"],
          "wireTransfer": False}
    for campo in ("name", "documentNumber", "costCentreType"):
        if m.get(campo):
            cm[campo] = m[campo]
    for campo in ("participant", "category"):
        if (m.get(campo) or {}).get("id"):
            cm[campo] = {"id": m[campo]["id"], "name": m[campo].get("name")}
    cm["costCentreDetails"] = []
    for c in centros:
        d = {"work": {"id": c["work"]["id"], "name": c["work"].get("name")}, "value": c["value"]}
        if (c.get("task") or {}).get("id"):
            d["task"] = {"id": c["task"]["id"]}
        cm["costCentreDetails"].append(d)
    dto["configuredMatch"] = cm
    dto["multipleConfiguredMatches"] = []
    return {"ouId": ou, "accountId": conta_id, "authenticatedUserId": usuario,
            "transactionDTO": dto}


def baixa_certa(parcela, valor: int, dia: str, conta_id: str) -> bool:
    """Uma baixa só, do valor, no dia do banco, nesta conta, vinda do OFX e
    com o título zerado."""
    if not isinstance(parcela, dict) or centavos(parcela.get("pendingValue")) != 0:
        return False
    baixas = parcela.get("paids") or []
    if len(baixas) != 1:
        return False
    b = baixas[0]
    return (centavos(b.get("paidValue")) == abs(valor)
            and str(b.get("payingDate") or "")[:10] == dia
            and (b.get("account") or {}).get("id") == conta_id
            and (b.get("transactionRegistry") or {}).get("origin") == "OFX")
