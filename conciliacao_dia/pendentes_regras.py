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

Travas (financeiro, 23/12/2026): mesma conta, vencimento = dia do banco, valor
igual, sem baixa, contrato e medição conferindo. Só pagamento; entrada nunca
foi provada por esta rota. Dado que não veio NEGA. Título recusado que também
serviria à linha é RIVAL: o que sobrou não vira "par único" por falta dele.
"""
from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import util
from pagamentos_dia import agendamentos_sicoob as ag
from pagamentos_dia.relatorio import contrato_e_medicao

from . import importados

#: Onde o Sicoob corta o NAME do OFX (medido em 23/12/2026).
CORTE_DO_NAME = 32


OUTRA_CONTA, OUTRO_VALOR = "título de outra conta", "valor do título é outro"
VENCE = "título vence em "
SO_HTML = "CONFIRA: só o HTML do dia separa dos outros títulos iguais"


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


def mesmo_historico(do_erp: str, do_ofx: str) -> bool:
    """O ERP devolve cada letra acentuada como U+FFFD ("D\ufffdB.TIT")."""
    if _norm(do_erp) == _norm(do_ofx):
        return True
    padrao = re.escape(" ".join(str(do_erp or "").split())).replace("\ufffd", ".")
    return "\ufffd" in str(do_erp) and bool(
        re.fullmatch(padrao, " ".join(str(do_ofx or "").split()), re.I))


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


def _iso(br) -> str:
    return "-".join(reversed(str(br or "").split("/")))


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
                                            "favorecido": str(e.get("favorecido") or ""),
                                            "conta": str(conta.get("nome") or ""),
                                            "centavos": e.get("centavos"),
                                            "vence": _iso(e.get("vencimento"))})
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
            "baixas": len(parc["paids"]),
            "pagos": parc["paids"],
            "conta": ov["accountName"], "cc": cc, "desc": desc,
            "doc": str(sugestao.get("documentNumber") or "").strip(),
            "oc": str((ov.get("purchaseOrder") or {}).get("number") or "").strip(),
            "fav": str((sugestao.get("participant") or {}).get("name") or "").strip()}


def _pago_aqui(f: dict, dia: str, conta_id: str) -> bool:
    """Baixado pelo OFX DESTA conta neste dia: a linha dele já foi gasta."""
    return bool(f["pagos"]) and all(
        ((b or {}).get("transactionRegistry") or {}).get("origin") == "OFX"
        and str(b.get("payingDate") or "")[:10] == dia
        and (b.get("account") or {}).get("id") == conta_id for b in f["pagos"])


def _br(dia: str) -> str:
    return "/".join(reversed(dia.split("-")))


def _trava(f: dict, dia: str, valor: int, conta: str, incertos) -> str:
    if f["parcela"] in incertos:
        return "título com envio anterior sem confirmação: confira no ERP"
    if util.norm_espaco(f["conta"]) != util.norm_espaco(conta):
        return OUTRA_CONTA
    if f["baixas"] or f["aberto"] != f["valor"]:
        return "título já tem baixa"
    if f["valor"] != abs(valor):
        return OUTRO_VALOR
    if f["vence"] != dia:
        return VENCE + _br(f["vence"])
    return ""


# ------------------------------------------------- a linha é deste título?

def _nome_do_pix(nome: str) -> str:
    return re.sub(r"^\s*pix\s+(enviado|emitido)\s*:?\s*", "", nome or "", flags=re.I).strip()


def _e_pix(linha: LinhaOfx) -> bool:
    """Só no Pix o NAME é quem recebeu; no resto é a descrição digitada."""
    return any(_norm(x).startswith("PIX") for x in (linha.memo, linha.nome))


def _mesma_pessoa(nome: str, fav: str) -> int:
    """2 = é quem recebeu; 1 = só a marca (a primeira palavra própria) bate,
    alguém tem de conferir; 0 = não prova. Uma palavra qualquer em comum não
    conta: ramo e sobrenome aparecem no nome de meio mundo."""
    limpo, fav = _nome_do_pix(nome), ag.nome_de_quem_recebe(fav)
    do_banco, do_fav = _norm(limpo).split(), _norm(fav).split()
    if not do_banco or not do_fav:
        return 0
    proprias = [[x for x in nome if not x.isdigit()] for nome in (do_banco, do_fav)]
    if ag.pontos_do_nome({"favorecido": fav}, {"detalhe": limpo}):
        # Dois sobrenomes em comum são parentes; o primeiro nome decide.
        return 2 if all(proprias) and proprias[0][0] == proprias[1][0] else 1
    if do_fav[0] == "REEMBOLSO":
        pessoa = [x for x in do_fav[1:] if x not in ("ENG", "DE")]
        return 2 if len(pessoa) >= 2 and do_banco[:len(pessoa)] == pessoa else 0
    cortado = " ".join(do_banco)
    if len(nome) >= CORTE_DO_NAME and len(cortado) >= 10 and _norm(fav).startswith(cortado):
        return 2
    return int(len(do_fav[0]) >= 4 and do_fav[0] not in ag.GENERICAS and do_banco[0] == do_fav[0])


def _cortado(nome: str) -> bool:
    return len(nome) >= CORTE_DO_NAME - 1       # o espaço do corte some no fim


def _pela_descricao(nome: str, f: dict, do_html: str) -> int:
    """O NAME é a descrição digitada DESTE título? 2 = inteira, ou o começo
    dela no tamanho em que o banco corta; 1 = o corte caiu no meio de um
    número ("OC 1234" pode ser a 12345); 0 = não."""
    banco, cortado = _norm(nome), _cortado(nome)
    if len(banco) < 8 or not re.search(r"\d", banco):
        return 0
    html = _norm(do_html)
    if html and banco == html:
        return 2
    if html and cortado and html.startswith(banco):
        return 1 if banco[-1].isdigit() and html[len(banco)].isdigit() else 2
    cc = _norm(f["cc"][0])
    if len(f["cc"]) != 1 or not cc or not banco.startswith(cc + " "):
        return 0
    resto = banco[len(cc):].split()
    pela_metade = []

    def igual(lido, certo, ultimo):
        if not certo or lido == certo:
            return bool(certo)
        if not (ultimo and cortado and certo.startswith(lido)):
            return False
        if lido[-1].isdigit():
            pela_metade.append(lido)
        return True

    texto = _norm(f"{f['desc']} {f['fav']}").split()
    medicao = contrato_e_medicao(f["desc"])
    provou, i = False, 0
    while i < len(resto):
        t, fim = resto[i], len(resto) - 1
        if t == "C" and i + 3 <= fim and resto[i + 2] == "M":
            if not medicao or resto[i + 1] != medicao[0] or not igual(
                    resto[i + 3], medicao[1], i + 3 == fim):
                return 0
            provou, i = True, i + 4
        elif t in ("OC", "NF") and i < fim:
            if not igual(resto[i + 1], _norm(f["oc"] if t == "OC" else f["doc"]), i + 1 == fim):
                return 0
            provou, i = True, i + 2
        else:
            if igual(t, _norm(f["doc"]), i == fim):
                provou = True
            elif not any(igual(t, x, i == fim) for x in texto):
                return 0
            i += 1
    return 0 if not provou else 1 if pela_metade else 2


def _medicao(f: dict, textos) -> int:
    """Mestre de obra: 2 = contrato e medição conferem (ou não é medição);
    1 = ninguém os mostra; 0 = são outros."""
    certo = contrato_e_medicao(f["desc"])
    if not certo:
        return 2
    lidos = []
    for x in textos:
        m = re.search(r"\bC (\w+) M (\w+)\b", _norm(x))
        if not m:
            continue
        pela_metade = len(x) in (CORTE_DO_NAME - 1, CORTE_DO_NAME) and m.end() == len(_norm(x))
        if not (pela_metade and m[1] == _norm(certo[0]) and m[2] != _norm(certo[1])
                and _norm(certo[1]).startswith(m[2])):
            lidos.append(m.groups())
    if not lidos:
        return 1
    return 2 if all(x == (_norm(certo[0]), _norm(certo[1])) for x in lidos) else 0


# --------------------------------------------------------------- os pares

def _par(f, linha: LinhaOfx, html, prova, certo=True) -> Par:
    return Par(linha.dia, linha.centavos, linha.memo, linha.nome, f["parcela"], f["fav"],
               " | ".join(f["cc"]), f["doc"] or (f"OC {f['oc']}" if f["oc"] else ""),
               (html.get(f["parcela"]) or {}).get("descricao") or f["desc"], prova, certo)


def _casar_grupo(n: int, linhas, fichas, rivais, html):
    """(pares, "") ou ([], motivo) para `n` pendentes iguais no ERP. `rivais`:
    [(ficha, por que foi recusada)] da mesma conta e do mesmo valor."""
    if len(linhas) < n:
        return [], "não achei esta linha nos OFX guardados pelo app"

    def do_html(f, campo):
        return (html.get(f["parcela"]) or {}).get(campo, "")

    def descrito(ln, f):
        return _pela_descricao(ln.nome, f, do_html(f, "descricao"))

    def recebeu(ln, f):                       # o HTML, quando diz, ganha do cadastro
        return _mesma_pessoa(ln.nome, do_html(f, "favorecido") or f["fav"])

    def disputa(prova, ln):
        """(motivo, basta conferir): o rival que a mesma prova também serve."""
        quais = [m for f, m in rivais if prova(ln, f)]
        fatal = [m for m in quais if not m.startswith(VENCE)]
        return ("há outro título igual: " + (fatal or quais)[0] if quais else ""), not fatal

    grupos: dict[str, list[LinhaOfx]] = {}
    for ln in linhas:
        grupos.setdefault(_norm(ln.nome), []).append(ln)
    pares, presos, motivos = [], set(), []

    def fechar(dela, do_grupo, vagas, prova, certo):
        for f, ln in zip(dela, do_grupo[:vagas]):
            confere = _medicao(f, (ln.nome, do_html(f, "descricao")))
            presos.add(f["parcela"])
            if not confere:
                motivos.append("contrato ou medição diferente do título")
                continue
            pares.append(_par(f, ln, html, prova if confere == 2 else
                              "CONFIRA o contrato e a medição", certo and confere == 2))

    # 1) a descrição digitada no banco
    fortes = {nome: [f for f in fichas if descrito(g[0], f)] for nome, g in grupos.items()}
    donos = [f["parcela"] for fs in fortes.values() for f in fs]
    casados = set()
    for nome, g in grupos.items():
        dela = fortes[nome]
        if not dela:
            continue
        if len(dela) != len(g) or any(donos.count(f["parcela"]) > 1 for f in dela):
            return [], "mais de um título com a mesma descrição"
        # O texto cortado prova quando, no HTML inteiro, só estes títulos
        # começam assim: é de lá que ele foi colado.
        comecam = {k for k, v in html.items() if _norm(v.get("descricao")).startswith(nome)}
        so_estes = comecam == {f["parcela"] for f in dela}
        rival, basta_conferir = disputa(descrito, g[0])
        if rival:
            # A outra parcela do mesmo título tem a mesma OC: o HTML diz qual
            # é, se só ela está nele e nenhuma linha igual já foi conciliada.
            if basta_conferir and so_estes and len(linhas) == n:
                fechar(dela, g, len(g), SO_HTML, False)
                casados.add(nome)
            else:
                motivos.append(rival)
            continue
        inteira = so_estes or all(descrito(g[0], f) == 2 for f in dela)
        prova = ("descrição digitada no banco" if inteira else
                 "CONFIRA: o banco cortou o número no meio")
        if len(linhas) > n and _cortado(g[0].nome):
            if not so_estes:
                motivos.append("há linha igual já conciliada; não dá para saber qual falta")
                continue
            inteira, prova = False, "CONFIRA: há linha de mesmo valor já conciliada neste dia"
        fechar(dela, g, len(g), prova, inteira)
        casados.add(nome)
    if len(pares) > n:
        return [], "há mais títulos do que linhas pendentes"
    if len(pares) == n:
        return pares, ""

    # 2) a linha que não diz nada: só o HTML do dia
    resto = [f for f in fichas if f["parcela"] not in presos]
    no_html = [f for f in resto if f["parcela"] in html]
    if not any(grupos):
        if len(linhas) == n == len(no_html):
            unico = len(resto) == n and not rivais and not _e_pix(linhas[0])
            fechar(no_html, linhas, n,
                   "conta, valor, vencimento e HTML do dia" if unico else SO_HTML, unico)
        return pares, (motivos or ["o OFX não diz o que foi pago e o HTML do dia não resolve"])[0]

    # 3) quem recebeu, só no Pix
    pix = {nome: g for nome, g in grupos.items() if nome not in casados and _e_pix(g[0])}
    com_nome = {nome: g for nome, g in pix.items() if any(recebeu(g[0], f) for f in resto)}
    if len(linhas) > n and sum(map(len, com_nome.values())) != len(linhas):
        return [], "há linha igual já conciliada; não dá para saber qual falta"
    for g in com_nome.values():
        dela, vagas = [f for f in resto if recebeu(g[0], f)], min(len(g), n)
        certo, prova = True, "quem recebeu, conta, valor e vencimento"
        rival, basta_conferir = disputa(recebeu, g[0])
        if len(dela) > vagas or rival:
            so_dele = [f for f in dela if f["parcela"] in html]
            if len(so_dele) == vagas and basta_conferir:
                dela, certo, prova = so_dele, False, SO_HTML
            elif rival:
                motivos.append(rival)
                continue
        if len(dela) != vagas or any(f["parcela"] in presos for f in dela):
            motivos.append(f"{len(dela)} títulos possíveis para {vagas} linha(s) do banco")
            continue
        if certo and min(recebeu(g[0], f) for f in dela) < 2:
            certo, prova = False, "CONFIRA: só o começo do nome de quem recebeu bate"
        fechar(dela, g, vagas, prova, certo)
    if len(pares) > n:
        return [], "há mais títulos do que linhas pendentes"

    # 4) outro nome no banco, com um título só na conta, no dia, no valor e no HTML
    if (n == 1 == len(linhas) and not pares and not com_nome and pix
            and len(resto) == 1 == len(no_html)):
        rival, _ = disputa(recebeu, linhas[0])
        if rival:
            return [], rival
        fechar(resto, linhas, 1, "CONFIRA: o banco mostra outro nome para quem recebeu", False)
    if len(pares) == n:
        return pares, ""
    if not motivos and not all(_e_pix(ln) for ln in linhas):
        motivos.append("a descrição no banco não é a de nenhum título")
    return pares, (motivos or ["quem recebeu no banco não é o fornecedor do título"])[0]


def recusa(sugestao: dict, titulo, dia: str, valor: int, conta: str, incertos=()) -> str:
    """Por que este título não pode receber a linha, lido AGORA ("" = pode)."""
    f = _ficha(sugestao, titulo)
    if f is None:
        return "não consegui ler o título no ERP"
    return _trava(f, dia, valor, conta, incertos) or _formato(sugestao, titulo)


def montar(itens, titulos: dict, linhas_ofx, html: dict, conta: str,
           incertos=(), *, conta_id: str) -> tuple[list[Par], list[Sobra]]:
    """Os pares e as sobras de UMA conta. `titulos`: {parcela: {"parcela",
    "overview"}} lidos agora; `conta` e `conta_id`: o nome e o id no ERP."""
    grupos: dict[tuple, list] = {}
    for it in itens:
        t = it["transaction"]
        chave = (str(t["date"])[:10], centavos(t["amount"]), _norm(t.get("memo")))
        grupos.setdefault(chave, []).append(it)
    candidatos: list[tuple] = []
    for (dia, valor, _), do_grupo in grupos.items():
        linhas = [ln for ln in linhas_ofx
                  if (ln.dia, ln.centavos) == (dia, valor)
                  and mesmo_historico(do_grupo[0]["transaction"].get("memo"), ln.memo)]
        pares, motivo = [], ""
        if valor is None or valor >= 0:
            motivo = "entrada: concilie na tela do Mais Controle"
        else:
            sugestoes = {m["installmentId"]: m for it in do_grupo
                         for m in it.get("possibleMatches") or [] if m.get("installmentId")}
            fichas, recusas, rivais, pagos = [], [], [], []
            for parc, m in sugestoes.items():
                r = recusa(m, titulos.get(parc), dia, valor, conta, incertos)
                f = _ficha(m, titulos.get(parc))
                no_html = (html.get(parc) or {}).get("conta")
                if not r and no_html and util.norm_espaco(no_html) != util.norm_espaco(conta):
                    r = "o HTML do dia mostra este título em outra conta"
                if not r:
                    fichas.append(f)
                    continue
                recusas.append(r)
                # Pago pelo OFX já gastou a linha dele; pago à mão, não.
                if f and r not in (OUTRA_CONTA, OUTRO_VALOR):
                    aqui = parc not in incertos and _pago_aqui(f, dia, conta_id)
                    (pagos if aqui else rivais).append((f, r))
            # Cada pago pelo OFX tem de ter a linha dele, além das pendentes.
            no_banco = sum((ln.dia, ln.centavos) == (dia, valor) for ln in linhas_ofx)
            na_fila = sum(len(g) for (d, v, _), g in grupos.items() if (d, v) == (dia, valor))
            if no_banco < na_fila + len(pagos):
                rivais += pagos
            if any("ler o título" in r for r in recusas):
                motivo = "não consegui ler o título no ERP"
            elif fichas:
                pares, motivo = _casar_grupo(len(do_grupo), linhas, fichas, rivais, html)
            else:
                proprias = [r for r in recusas if r != OUTRA_CONTA]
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


def segurar_iguais(pares, nao_lidas: dict) -> tuple[list[Par], list[Sobra]]:
    """O ERP confunde linhas de mesma data, valor e histórico de contas
    diferentes: conciliar aqui faz sumir a de lá. `nao_lidas`: {nome da conta:
    linhas do OFX} das contas que não foram lidas nesta rodada."""
    livres, presos = [], []
    for x in pares:
        quem = next((nome for nome, linhas in nao_lidas.items() for ln in linhas
                     if (ln.dia, ln.centavos) == (x.dia, x.centavos)
                     and mesmo_historico(x.memo, ln.memo)), "")
        if quem:
            presos.append(Sobra(x.dia, x.centavos, x.memo, x.banco,
                                f"{quem} tem linha igual e não foi lida: leia as duas juntas"))
        else:
            livres.append(x)
    return livres, presos


def a_reler(itens, linhas_ofx, html: dict, conta: str) -> list[str]:
    """As parcelas do HTML desta conta que o banco parece ter pago no último
    dia do OFX e que não têm linha pendente: falta saber se têm baixa."""
    saidas = [ln for ln in linhas_ofx if ln.centavos < 0]
    if not saidas:
        return []
    dia = max(ln.dia for ln in saidas)
    banco = [ln.centavos for ln in saidas if ln.dia == dia]
    fila = [centavos(it["transaction"]["amount"]) for it in itens
            if str(it["transaction"]["date"])[:10] == dia]
    return [k for k, v in html.items()
            if v.get("vence") == dia and v.get("centavos")
            and util.norm_espaco(v.get("conta") or "") == util.norm_espaco(conta)
            and banco.count(-v["centavos"]) > fila.count(-v["centavos"])]


def sumidas(parcelas: dict, html: dict, dia: str) -> list[Sobra]:
    """Das relidas, as que seguem abertas: pagas no banco e sem pendente."""
    return [Sobra(dia, -html[k]["centavos"], "", html[k]["favorecido"],
                  f"{html[k]['descricao']}: há linha no banco, mas ela não está nas pendentes e o "
                  "título segue aberto. Confira, para não pagar de novo")
            for k, t in parcelas.items()
            if not t.get("paids") and centavos(t.get("pendingValue"))]


# --------------------------------------------------------------- o pedido

def _centros(m: dict) -> list:
    return [c for c in m.get("costCentreDetails") or [] if (c.get("work") or {}).get("id")]


def _rateio(centros) -> Counter:
    """{(id da obra, centavos): quantas linhas}."""
    return Counter(((c.get("work") or {}).get("id"), centavos(c.get("value")))
                   for c in centros or [])


def parcelado(titulo) -> int:
    """Quantas parcelas o título tem; 0 se é uma só ou se o ERP não disse."""
    n = ((titulo or {}).get("overview") or {}).get("numberOfFinancingInstallments")
    return n if type(n) is int and n >= 2 else 0


def rateio_do_titulo(m: dict, titulo) -> bool:
    """A sugestão traz o centro de custo do TÍTULO parcelado, e não o da
    parcela? A tela o manda como veio, e o título não muda (medido em
    23/12/2026 em dois títulos conciliados na tela). O ERP pode repetir as
    linhas, todas o mesmo tanto e no máximo uma vez por parcela."""
    n = parcelado(titulo)
    certo = _rateio(titulo["overview"].get("costCentres")) if n else {}
    if not certo or any(obra is None or valor is None for obra, valor in certo):
        return False
    vindo, valor = _rateio(_centros(m)), centavos(m.get("value"))
    total = sum(v * k for (_, v), k in certo.items())
    vezes = {vindo[x] / k for x, k in certo.items()}
    return (valor is not None and total > valor and vindo.keys() == certo.keys()
            and len(vezes) == 1 and vezes <= set(range(1, n + 1)))


def _formato(m: dict, titulo=None) -> str:
    """Por que esta sugestão não pode ser enviada ("" = pode)."""
    if (m.get("paidId") or m.get("receiptId") or m.get("accountExchangeId")
            or m.get("wireTransfer") or m.get("work") or (m.get("nature") or {}).get("id")):
        return "a sugestão do ERP veio num formato ainda não testado"
    centros = _centros(m)
    if not centros or len(centros) != len(m.get("costCentreDetails") or []):
        return "título sem centro de custo na sugestão do ERP"
    if (sum(centavos(c.get("value")) or 0 for c in centros) != centavos(m.get("value"))
            and not rateio_do_titulo(m, titulo)):
        return "o centro de custo não soma a parcela nem é o do título inteiro"
    return ""


def corpo_do_pedido(item: dict, parcela: str, *, ou: str, conta_id: str, usuario: str,
                    titulo=None) -> dict:
    """O que a tela manda no "Conciliar" (POST /import), lido do código dela e
    de uma conciliação feita à mão em 23/12/2026. O que o teste não provou
    (transferência, natureza, título com baixa) é recusado."""
    dto = copy.deepcopy(item)
    m = next((x for x in dto["possibleMatches"] if x.get("installmentId") == parcela), None)
    if m is None:
        raise FormatoNaoPrevisto("o ERP deixou de sugerir este título")
    porque = _formato(m, titulo) or ("o ERP já traz outro título confirmado nesta linha" if any(
        x.get("confirmedMatch") for x in dto["possibleMatches"]) else "")
    if porque:
        raise FormatoNaoPrevisto(porque)
    centros = _centros(m)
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


def mesmo_rateio(antes, depois) -> bool:
    """O centro de custo do título continua o mesmo depois da baixa?"""
    a, b = (_rateio(((t or {}).get("overview") or {}).get("costCentres")) for t in (antes, depois))
    return bool(a) and a == b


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
