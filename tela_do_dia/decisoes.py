# -*- coding: utf-8 -*-
"""As decisões que a tela do dia toma e que não precisam de janela.

O `frame.py` só mostra e pergunta. O que decide — se dá para gerar, o que
aparece como "—", que movimento à mão é válido, quais operações seguram — mora
aqui, com teste sem Tk (a máquina do dono não roda teste de tela sem
liberação).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

import util

from .valores import brl, ler_valor_editado

ZERO = Decimal("0.00")
TRACO = "—"
#: A opção de origem do movimento à mão que entra de FORA do painel (o sócio
#: ou o investidor que aporta na mãe). Vira `origem=None`.
DE_FORA = "de fora (sócio ou investidor)"


# ------------------------------------------------------------- passo 3
def celulas_do_aporte(conta) -> tuple[str, str, str, str]:
    """(mínimo, definido, falta ratear, saldo final) de uma `AporteDaConta`.

    Conta sem saldo do sistema mostra "—" nos três números que dependem do
    saldo: o `AporteDaConta` devolve zero ali para não quebrar a soma, e zero
    na tela seria ler "não precisa de aporte" onde a verdade é "não sei"."""
    if conta.sem_saldo:
        return TRACO, brl(conta.definido), TRACO, TRACO
    return (brl(conta.minimo), brl(conta.definido), brl(conta.falta_ratear),
            brl(conta.saldo_final))


def novo_movimento(origem: str, destino: str, valor_texto, rotulos):
    """(origem ou None, destino, Decimal) de um movimento «À MÃO» digitado.

    Levanta ValueError com o motivo. Destino e origem têm de ser contas do
    painel (o Excel só tem linha para elas); "de fora" vira origem None."""
    rotulos = set(rotulos)
    origem = (origem or "").strip()
    destino = (destino or "").strip()
    if not origem:
        # Vazio NÃO é "de fora": numa transferência, é a origem esquecida — e
        # tratá-la como de fora somaria dinheiro que não saiu de conta nenhuma.
        raise ValueError("escolha a origem do movimento")
    de = None if origem == DE_FORA else origem
    if destino not in rotulos:
        raise ValueError(f"o destino {destino!r} não é conta do painel")
    if de is not None and de not in rotulos:
        raise ValueError(f"a origem {de!r} não é conta do painel")
    if de == destino:
        raise ValueError("origem e destino são a mesma conta")
    valor = ler_valor_editado(valor_texto)
    if valor <= ZERO:
        raise ValueError("o valor tem de ser maior que zero")
    return de, destino, valor


def movimentos_validos(a_mao, rotulos) -> list:
    """Os que o Excel recebe: destino conta do painel e valor > 0 — os mesmos
    que a tela soma (`aportes.montar_aportes` ignora os outros, com alerta). O
    Excel recusaria o resto, e a tela e o Excel têm de contar a mesma coisa."""
    rotulos = set(rotulos)
    return [(o, d, v) for o, d, v in (a_mao or ())
            if d in rotulos and v is not None and v > ZERO]


def descrever_movimento(mov) -> str:
    origem, destino, valor = mov
    return f"{origem or 'de fora'} → {destino}: {brl(valor)}"


def nova_distribuicao(origem: str, socio: str, valor_texto, rotulos, socios=None,
                      definidos=None, regras=(), entidades=None):
    """(conta de origem, quem recebe, Decimal) de uma distribuição de lucros
    digitada (item A, 22/10/2026). Levanta ValueError com o motivo.

    A origem é conta do painel (é de lá que o dinheiro SAI: soma no E dela e
    no mínimo). Quem recebe é sócio, investidor ou empresa do cadastro da aba
    Aportes, ou OUTRA conta do painel (a SPE distribui para a empresa sócia,
    dono 23/10/2026) — `socios` é a lista da janela, quando a tela a tem; com
    ela, nome fora da lista é recusado (a aba Aportes não o acharia). Conta do
    painel escrita com outra caixa vira o rótulo EXATO: o SUMIF do Excel
    ignora maiúsculas e a tela não, e os dois têm de contar a mesma coisa.
    O par que a aba Regras já define como distribuição (`definidos`,
    `regras`; com `entidades`, também pelo cadastro resolvido) é recusado: à
    mão por cima seria o dobro."""
    from .para_aportes import distribuicao_da_regras
    origem = (origem or "").strip()
    socio = (socio or "").strip()
    if not origem:
        raise ValueError("escolha a conta de origem")
    if origem not in set(rotulos):
        raise ValueError(f"a origem {origem!r} não é conta do painel")
    if not socio:
        raise ValueError("escolha o sócio ou investidor que recebe")
    socio = rotulo_do_painel(socio, rotulos) or socio
    if socio.casefold() == origem.casefold():
        raise ValueError(f"{socio!r} é a própria conta de origem")
    ja = distribuicao_da_regras(origem, socio, definidos, regras, entidades)
    if ja is not None:
        raise ValueError(f"essa distribuição já vem da aba Regras ({brl(ja)}); ajuste lá")
    if socios is not None and socio not in set(socios):
        raise ValueError(f"{socio!r} não está no cadastro da aba Aportes — escolha da lista")
    valor = ler_valor_editado(valor_texto)
    if valor <= ZERO:
        raise ValueError("o valor tem de ser maior que zero")
    return origem, socio, valor


def rotulo_do_painel(nome: str, rotulos) -> str | None:
    """O rótulo do painel que é `nome` pelo critério do SUMIF do Excel (texto
    igual, sem diferença de maiúsculas), ou None."""
    alvo = (nome or "").strip().casefold()
    for r in rotulos or ():
        if r.casefold() == alvo:
            return r
    return None


#: Palavras que fazem de um nome do cadastro uma EMPRESA (sem acento, maiúsculo).
#: Só ORDENA a lista "Para" (pessoas primeiro): não tira ninguém dela.
_DE_EMPRESA = re.compile(
    r"\b(?:LTDA|S\s*/?\s*A|SPE|EIRELI|ME|EPP|HOLDING|PARTICIPACOES|EMPREENDIMENTOS|"
    r"ENGENHARIA|INCORPORACOES|INCORPORADORA|CONSTRUTORA|CONSTRUCOES|COMERCIO|SERVICOS|"
    r"CONDOMINIO|ASSOCIACAO|INSTITUTO|BANCO|EMPRESA|SUBCONTA)\b")


def _cara_de_empresa(nome: str, dado: dict) -> bool:
    texto = util.norm_espaco(f"{nome} {(dado or {}).get('nome_oficial') or ''}")
    return bool(_DE_EMPRESA.search(texto))


def socios_do_cadastro(entidades, rotulos, aportadores=(), origem=None) -> list[str]:
    """Quem pode receber uma distribuição, para a lista "Para" da janela:

    1. as PESSOAS do cadastro da aba Aportes (é por ele que o "Mandar" casa) —
       sem conta no ERP, ou aportador da aba Regras (`aportadores`, casado
       pelo nome completo) — e sem cara de empresa;
    2. depois as EMPRESAS do cadastro e as contas do PAINEL (`rotulos`), menos
       a própria `origem` (dono, 23/10/2026: a SPE distribui lucro para a
       empresa sócia, que é conta do painel — a lista só tinha pessoas).

    Ordem alfabética dentro de cada grupo. A conta que está no painel E no
    cadastro aparece UMA vez, pelo rótulo do painel: é ele que o Excel
    (SUMIF da seção «À MÃO») e a tela somam no destino. Casa pela MESMA regra
    do envio (`para_aportes.casar_no_cadastro`): só o nome ou a conta do ERP
    escondem o nome do cadastro; casamento ambíguo ou só pelo número deixa
    os nomes do cadastro à vista (o "Mandar" dá a pendência). A subconta de
    investidor nunca entra (ela só RECEBE aporte), nem a conta do painel que
    é uma delas — também quando só o número bate."""
    from aportes.dados import INVESTIDOR_PREFIXO

    from .para_aportes import casar_no_cadastro, numero_de_subconta_de_investidor
    rotulos = list(dict.fromkeys(rotulos or ()))
    entidades = entidades or {}
    dos_aportadores = {util.norm_espaco(a) for a in aportadores or () if a}
    do_painel, contas = set(), []
    for r in rotulos:
        c = casar_no_cadastro(r, entidades)
        if str(c.nome or "").startswith(INVESTIDOR_PREFIXO) or \
                numero_de_subconta_de_investidor(r, entidades):
            if c.nome is not None:
                do_painel.add(c.nome)
            continue
        if c.como in ("nome", "conta"):
            do_painel.add(c.nome)
        contas.append(r)
    pessoas, empresas = [], []
    for n, dado in entidades.items():
        if (str(n).startswith(INVESTIDOR_PREFIXO) or n in do_painel
                or numero_de_subconta_de_investidor(n, entidades)):
            continue
        oficial = util.norm_espaco((dado or {}).get("nome_oficial") or "")
        pessoa = not _cara_de_empresa(n, dado) and (
            (dado or {}).get("conta") is None or util.norm_espaco(n) in dos_aportadores
            or (oficial and oficial in dos_aportadores))
        (pessoas if pessoa else empresas).append(n)
    alvo = (origem or "").strip().casefold()
    empresas.extend(r for r in contas if r.casefold() != alvo)

    def ordem(nome):
        return util.sem_acento(str(nome)).casefold()
    return sorted(pessoas, key=ordem) + sorted(empresas, key=ordem)


def distribuicoes_validas(distribuicoes, rotulos) -> list:
    """As que o Excel recebe: origem conta do painel e valor > 0 — as mesmas
    que a tela soma (`aportes.montar_aportes` ignora as outras, com alerta)."""
    rotulos = set(rotulos)
    return [(o, s, v) for o, s, v in (distribuicoes or ())
            if o in rotulos and v is not None and v > ZERO]


def descrever_distribuicao(dist) -> str:
    origem, socio, valor = dist
    return f"distribuição de lucros {origem} → {socio}: {brl(valor)}"


#: O tipo de cada movimento à mão, como o HTML e o Registro o escrevem.
TIPO_APORTE_NA_MAE = "Aporte que entra na mãe"
TIPO_TRANSFERENCIA = "Transferência entre contas"
TIPO_DISTRIBUICAO = "Distribuição de lucros"
#: O aporte definido na aba Regras do MODELO (o painel e o Excel do dia).
TIPO_APORTE_REGRAS = "Aporte (aba Regras)"
#: Tipo da aba Regras que não é aporte, transferência nem distribuição (ou
#: está em branco): só informativo no HTML, nunca soma na conta (25/11/2026).
TIPO_OUTRO_REGRAS = "Movimento (aba Regras)"


def _tipo_da_regra(tipo: str) -> str:
    t = util.sem_acento(tipo or "").casefold().strip()
    if t.startswith("transf"):
        return TIPO_TRANSFERENCIA
    if t.startswith("distribui"):
        return TIPO_DISTRIBUICAO
    if t.startswith("aporte"):
        return TIPO_APORTE_REGRAS
    return TIPO_OUTRO_REGRAS


def contas_que_aportam(movimentos, contas_erp, rotulo_de) -> list[str]:
    """As contas do ERP que mandam dinheiro no dia (aporte, transferência ou
    distribuição), da que manda mais para a que manda menos — a ordem do
    topo do HTML (dono, 28/10/2026: "1º a principal aportante/distribuidora
    do dia; 2º se tiver mais alguém aportando/distribuindo").

    `movimentos`: as linhas de `movimentos_do_dia` ({de, valor}); `de` é o
    rótulo do painel (ou um nome de fora, que não casa com conta nenhuma).
    `rotulo_de(conta_erp)` dá o rótulo do painel da conta, ou "" sem linha.
    Empate fica em ordem alfabética do nome do ERP."""
    soma: dict[str, Decimal] = {}
    for m in movimentos or ():
        valor = m.get("valor")
        if valor is None or valor <= ZERO:
            continue
        de = util.norm_espaco(m.get("de") or "")
        soma[de] = soma.get(de, ZERO) + valor
    achadas = []
    for conta in contas_erp or ():
        total = soma.get(util.norm_espaco(rotulo_de(conta) or ""))
        if total:
            achadas.append((-total, util.norm_espaco(conta), conta))
    return [c for *_x, c in sorted(achadas)]


def movimentos_do_dia(a_mao, distribuicoes, definidos=None, regras=(),
                      rotulos=(), entidades=None) -> list[dict]:
    """TODOS os movimentos definidos do dia que não são pagamento de conta
    (de, para, tipo e valor), para o HTML pô-los na conta que manda (dono,
    03/12/2026). `propria`: a aba Regras diz que sai de conta nossa — sem
    achar a conta, não vira pedido a quem é de fora. `aviso`: a distribuição à
    mão de um par que a aba Regras já define (qualquer valor) é informada, e
    não paga de novo; o painel já a acusa como "em dobro".

    Primeiro os da aba Regras (`definidos`: {(destino, aportador): valor},
    os mesmos do painel e do Excel — aporte, transferência ou distribuição,
    pelo tipo da regra; revisão geral de 22/10/2026, achado 1), depois os à
    mão que não repetem um deles, depois as distribuições. Repetido = mesmo
    de, para e valor; o à mão "de fora" repete a regra cujo aportador não é
    conta do painel (`rotulos`). Cada linha da Regras apaga no máximo UM à
    mão. Valor zero ou negativo, ou par fora da aba Regras, fica de fora,
    como na tela e no Excel."""
    from .para_aportes import distribuicao_da_regras
    linhas = []
    tipo_do_par = {(r.destino, r.aportador): r.tipo for r in regras or ()}
    proprias = {(r.destino, r.aportador) for r in regras or () if getattr(r, "do_painel", False)}
    rotulos = {util.norm_espaco(r) for r in rotulos or ()}
    das_regras = []
    for (destino, aportador), valor in (definidos or {}).items():
        if valor is None or valor <= ZERO or (destino, aportador) not in tipo_do_par:
            continue
        das_regras.append((aportador, destino, valor))
        linhas.append({"de": aportador, "para": destino,
                       "tipo": _tipo_da_regra(tipo_do_par[(destino, aportador)]),
                       "valor": valor,
                       **({"propria": True} if (destino, aportador) in proprias
                          and util.norm_espaco(aportador) not in rotulos else {})})

    def repete(origem, destino, valor) -> bool:
        for i, (de, para, v) in enumerate(das_regras):
            if v != valor or util.norm_espaco(para) != util.norm_espaco(destino):
                continue
            if (util.norm_espaco(de) == util.norm_espaco(origem) if origem
                    else util.norm_espaco(de) not in rotulos):
                del das_regras[i]
                return True
        return False

    for origem, destino, valor in (a_mao or ()):
        if valor is None or valor <= ZERO or repete(origem, destino, valor):
            continue
        linhas.append({"de": origem or DE_FORA, "para": destino,
                       "tipo": TIPO_TRANSFERENCIA if origem else TIPO_APORTE_NA_MAE,
                       "valor": valor})
    for origem, socio, valor in (distribuicoes or ()):
        if valor is None or valor <= ZERO:
            continue
        ja = distribuicao_da_regras(origem, socio, definidos, regras, entidades)
        linhas.append({"de": origem, "para": socio, "tipo": TIPO_DISTRIBUICAO, "valor": valor,
                       **({"aviso": f"em dobro: a aba Regras já define {brl(ja)} para este par"}
                          if ja is not None else {})})
    return linhas


# ------------------------------------------------------------- passo 4
def motivo_sem_excel(leitura, saldos, exigir_todos_os_saldos: bool) -> str:
    """Vazio = pode gerar. Leitura interrompida nunca vira Excel ("a pagar 0")
    e saldo ausente, com a config exigindo, é aporte calculado sobre zero —
    a mesma trava do `conciliacao/validate.py`."""
    if leitura is None:
        return "Busque os pagamentos e os saldos primeiro."
    if leitura.interrompida:
        return "A leitura foi interrompida — busque de novo."
    if exigir_todos_os_saldos:
        faltam = [ln.rotulo for ln in saldos if ln.saldo_do_dia is None]
        if faltam:
            return ("O sistema não trouxe o saldo de: " + ", ".join(faltam)
                    + ". O Excel calcularia o aporte sobre saldo zero — digite o "
                    "saldo do banco dessas contas ou busque de novo.")
    return ""


def motivo_sem_geradores(leitura) -> str:
    """Planilha por conta, HTML e Remessa precisam da apuração inteira."""
    if leitura is None:
        return "Busque os pagamentos e os saldos primeiro."
    if leitura.interrompida:
        return "A leitura foi interrompida — busque de novo."
    if leitura.entradas is None:
        return "Nenhum pagamento a apurar no período."
    return ""


def contas_sem_saldo(saldos) -> set[str]:
    return {ln.rotulo for ln in saldos if ln.saldo_do_dia is None}


# ------------------------------------------------- envio à aba Aportes
def separar_envio(envio, mandar_sem_saldo: bool):
    """(mandadas, seguradas): as operações de `envio.itens` que vão e as que a
    tela segura (conta sem saldo, quando o dono disse não). Por IDENTIDADE do
    objeto, como `para_aportes.marcar_enviados` — duas operações iguais em
    valor continuam sendo duas."""
    segurar = set() if mandar_sem_saldo else {id(op) for op in envio.sem_saldo}
    mandadas, seguradas = [], []
    for op, _chaves in envio.itens:
        (seguradas if id(op) in segurar else mandadas).append(op)
    return mandadas, seguradas


def _linha_do_envio(p) -> str:
    return f"{p.aportador} → {p.destino} ({brl(p.valor)}): {p.motivo}"


def linhas_do_envio(envio) -> tuple[list[str], list[str]]:
    """(pendências, avisos) em texto. Pendência NÃO foi; aviso foi, confira."""
    return ([_linha_do_envio(p) for p in envio.pendentes],
            [_linha_do_envio(p) for p in envio.avisos])


def linhas_informativas(envio) -> list[str]:
    """O que não vai e está certo não ir (transferência entre contas da
    mesma empresa): o Registro informa, sem o "[!]" de erro."""
    return [_linha_do_envio(p) for p in getattr(envio, "informativos", ())]


# ------------------------------------------------------------- passo 2
def celulas_da_conta(conta) -> tuple[str, str, str, str]:
    """(vão sair, a pagar, bloqueados, situação) de uma `PagamentosDaConta`,
    nas colunas do desenho aprovado: quantos saem da conta e quanto, quantos
    estão bloqueados (e quanto somam, que NÃO entra no a pagar). O já enviado
    em remessa soma no a pagar (o banco ainda vai debitá-lo) e aparece na
    situação, separado dos bloqueados: não se gera de novo, mas sai. Da
    conferência (entrega 2) a situação cita "N liberado(s)", "N à mão" e
    "N desmarcado(s) (fora)" — o desmarcado não soma em nada."""
    bloqueados = (f"{len(conta.bloqueados)} · {brl(conta.valor_bloqueado)}"
                  if conta.bloqueados else "0")
    partes = [conta.motivo_fora] if conta.motivo_fora else []
    if conta.ja_enviados:
        partes.append(f"{len(conta.ja_enviados)} já enviado · "
                      f"{brl(conta.valor_ja_enviado)} (soma no a pagar)")
    # `getattr`: objetos da entrega 1 não têm os campos da conferência.
    liberados = len(getattr(conta, "liberados", ()))
    a_mao = len(getattr(conta, "a_mao", ()))
    desmarcados = len(getattr(conta, "desmarcados", ()))
    if liberados:
        partes.append(f"{liberados} liberado" + ("s" if liberados > 1 else ""))
    if a_mao:
        partes.append(f"{a_mao} à mão")
    if desmarcados:
        partes.append(f"{desmarcados} desmarcado" + ("s" if desmarcados > 1 else "") + " (fora)")
    return str(conta.qtd_a_pagar), brl(conta.a_pagar), bloqueados, " · ".join(partes)


# ------------------------------------------------- erro com o motivo
def detalhe_do_erro(erro) -> str:
    """A linha do Registro que diz o QUE caiu: "detalhe: <Tipo>: <mensagem>".

    O recado amigável (`widgets.recado_de_erro`) ficou genérico demais para
    o "Não consegui ler o dia." de 21 e 22/10/2026 (ErpErro/ErpError sem
    detalhe). Uma linha só, com teto: o traceback inteiro vai para o
    diagnostico.log."""
    texto = " ".join(str(erro or "").split())[:300] or "(sem mensagem)"
    return f"detalhe: {type(erro).__name__}: {texto}"


# ------------------------------------------------- período (campo de datas)
FORMATO_DATA = "%d/%m/%Y"
#: Para trás de hoje (e o período inteiro na aba PF). Eram 31; em 23/12/2026 o
#: Gustavo buscou os vencidos desde 01/11 (53 dias) na PJ e foi recusado. A
#: leitura só dos em aberto é que deixa o período maior caber.
MAXIMO_DE_DIAS = 92
#: Para a frente de hoje: o que dá para adiantar.
MAXIMO_A_FRENTE = 31


def textos_sugeridos(hoje) -> tuple[str, str]:
    """O DE/ATÉ com que os campos nascem: a sugestão de `sugerir_periodo`
    (hoje e os dias não úteis logo antes; numa segunda, sáb..seg)."""
    from conciliacao.models import sugerir_periodo
    p = sugerir_periodo(hoje)
    return f"{p.inicio:{FORMATO_DATA}}", f"{p.fim:{FORMATO_DATA}}"


def _data(texto: str, campo: str):
    import datetime as _dt
    try:
        return _dt.datetime.strptime((texto or "").strip(), FORMATO_DATA).date()
    except ValueError:
        raise ValueError(f"Data inválida em {campo}: '{(texto or '').strip()}' — "
                         "use dd/mm/aaaa.") from None


def periodo_da_busca(txt_ini: str, txt_fim: str, sugerido, hoje):
    """O período do DIA que o Buscar lê (`busca_do_dia` sem os adiantados)."""
    return busca_do_dia(txt_ini, txt_fim, sugerido, hoje)[0]


def busca_do_dia(txt_ini: str, txt_fim: str, sugerido, hoje):
    """`(periodo, adiantar_ate)`: o que o Buscar lê (pedido do dono, 22/10/2026: "já senti falta
    de selecionar as datas aqui").

    **ATÉ depois de hoje adianta boletos** (dono, 29/10/2026: "às vezes o
    diretor pede para já adiantar os boletos que vão vencer nos próximos
    dias"). O período do dia vai até HOJE (o dia de trabalho continua
    sendo hoje: saldo, nuvem, aportes, Excel); de amanhã até o ATÉ
    (`adiantar_ate`) só entra o que se paga por código de barras
    (`leitura_do_dia.separar_adiantados`). ATÉ até hoje: `adiantar_ate` é
    None e nada muda. DE depois de hoje vira hoje.

    - O que está nos campos vale; invertido, troca (como a Remessa/Retorno);
      data que não é dd/mm/aaaa levanta `ValueError` com o recado.
    - Os campos AINDA com a sugestão que o app pôs (`sugerido`), de outro
      dia — o app aberto de um dia para o outro —, viram a sugestão de HOJE:
      ninguém escolheu ontem, e ler ontem calado seria o pior erro aqui.

    O dia de trabalho é o ATÉ (`periodo.fim`): o JSON do dia, a nuvem do dia
    (liberações, agendados, lista do diretor), a data dos aportes e o Excel
    são desse dia. O Sicoob só é lido quando ele é hoje
    (`saldo_sicoob.recusa_pela_data`)."""
    from conciliacao.models import Periodo, sugerir_periodo
    atual = ((txt_ini or "").strip(), (txt_fim or "").strip())
    if sugerido is not None and atual == tuple(sugerido) and atual != textos_sugeridos(hoje):
        return sugerir_periodo(hoje), None
    ini, fim = _data(atual[0], "DE"), _data(atual[1], "ATÉ")
    ini, fim = min(ini, fim), max(ini, fim)
    # Um teto para cada lado de hoje: `MAXIMO_DE_DIAS` e `MAXIMO_A_FRENTE`.
    dias = (min(fim, hoje) - ini).days + 1
    if dias > MAXIMO_DE_DIAS:
        raise ValueError(f"O período tem {dias} dias; o máximo é {MAXIMO_DE_DIAS} dias. "
                         "Para mais, busque em partes.")
    if (fim - hoje).days > MAXIMO_A_FRENTE:
        raise ValueError(f"Dá para adiantar boletos até {MAXIMO_A_FRENTE} dias à frente: o ATÉ "
                         f"máximo hoje é {hoje + _um_dia() * MAXIMO_A_FRENTE:%d/%m/%Y}.")
    if fim > hoje:
        return Periodo(min(ini, hoje), hoje), fim
    return Periodo(ini, fim), None


#: A aba PF paga à mão, pelo QR e pelo código da tela: nada vai sozinho ao
#: banco. Por isso lê vencidos antigos e os próximos dias juntos (Gustavo,
#: 23/12/2026: 01/11/2026 a 03/01/2027, filtrando por data no HTML).
def periodo_das_pf(txt_ini: str, txt_fim: str, hoje):
    """O período do HTML das PF: DE e ATÉ como escritos (invertidos, troca),
    com o ATÉ no máximo `MAXIMO_A_FRENTE` à frente."""
    from conciliacao.models import Periodo
    ini, fim = _data((txt_ini or "").strip(), "DE"), _data((txt_fim or "").strip(), "ATÉ")
    ini, fim = min(ini, fim), max(ini, fim)
    dias = (fim - ini).days + 1
    if dias > MAXIMO_DE_DIAS:
        raise ValueError(f"O período tem {dias} dias; o máximo é {MAXIMO_DE_DIAS} dias. "
                         "Para mais, gere em partes.")
    if (fim - hoje).days > MAXIMO_A_FRENTE:
        raise ValueError(f"O ATÉ máximo hoje é {hoje + _um_dia() * MAXIMO_A_FRENTE:%d/%m/%Y}.")
    return Periodo(ini, fim)


def campos_de_outro_dia(atuais, escritos, dia_escrito, hoje) -> bool:
    """Revisão de dinheiro (29/10/2026): o ATÉ no futuro que o app deixou
    nos campos ao adiantar, com o app aberto de um dia para o outro, NÃO
    vale no dia seguinte (releria ontem inteiro calado). True = os campos
    ainda são os que o app escreveu, e num dia que não é hoje."""
    return (escritos is not None and dia_escrito is not None and dia_escrito != hoje
            and tuple(atuais) == tuple(escritos))


def frase_dos_adiantados(periodo, adiantar_ate) -> str:
    """O que o Buscar avisa ao adiantar (vazio sem adiantados)."""
    if adiantar_ate is None:
        return ""
    amanha = periodo.fim + _um_dia()
    return (f"Adiantando boletos: de {periodo.inicio:%d/%m} a {periodo.fim:%d/%m} tudo, e de "
            f"{amanha:%d/%m} a {adiantar_ate:%d/%m} só o que se paga por código de barras "
            "(boleto, guia, conta de consumo). Eles entram no dia de hoje.")


def _um_dia():
    import datetime as _dt
    return _dt.timedelta(days=1)


def pergunta_saldo_de_agora(periodo, lido_em, acao: str = "Gerar") -> str:
    """Vazio = o dia de trabalho é o dia em que os saldos foram lidos. Com o
    ATÉ no passado, os saldos (sistema E Sicoob) são os de AGORA, não os
    daquele dia: Excel do dia e "Mandar para Aportes" perguntam antes, com
    padrão "não" (revisão do pacote, 22/10/2026)."""
    if periodo.fim >= lido_em:
        return ""
    return f"O saldo é o de agora, não o de {periodo.fim:%d/%m}. {acao} mesmo assim?"


def periodo_na_tela(periodo, hoje=None, adiantar_ate=None) -> str:
    """O texto do período lido. Sem aviso de feriado: sem calendário não há
    como saber quando avisar ("o dia útil anterior ficou fora" vale em todo
    dia útil, e aviso que aparece sempre é ruído) — com o campo de datas
    (22/10/2026), o dono escolhe o período do dia seguinte a um feriado.

    Com `hoje` e o ATÉ em outro dia, diz qual é o dia de trabalho e que os
    saldos (sistema e Sicoob) são os de agora — e o Sicoob nem é lido."""
    texto = f"Pagamentos de {periodo.inicio:%d/%m} a {periodo.fim:%d/%m}"
    if hoje is not None and periodo.fim != hoje:
        texto += (f" · dia de trabalho {periodo.fim:%d/%m}: os saldos (sistema e Sicoob) "
                  f"são os de agora, não os de {periodo.fim:%d/%m}; o Sicoob não é lido — "
                  "confira antes do Excel e dos aportes")
    if adiantar_ate is not None and adiantar_ate > periodo.fim:
        texto += (f" + boletos adiantados até {adiantar_ate:%d/%m} (já somam no a pagar "
                  "e no aporte)")
    return texto


# ------------------------------------------------- arquivo e data do dia
def pergunta_sobrescrever(destino) -> str:
    """Vazio = o Excel do dia ainda não existe. O nome é o mesmo do painel da
    aba "Saldo de pagamentos" (as duas convivem): sobrescrever sem perguntar
    apagaria o que a outra gerou."""
    if not destino.exists():
        return ""
    return (f"Já existe {destino.name} (pode ter sido gerado pela aba Saldo de "
            "pagamentos ou por esta mesma aba).\n\nSubstituir pelo desta tela?")


def data_das_operacoes(periodo):
    """A data dos aportes mandados para a aba Aportes: a do dia de trabalho
    (`periodo.fim`, que é também o arquivo onde o envio fica anotado), e não a
    do relógio — tela aberta depois da meia-noite mandaria com a data de
    amanhã e anotaria no arquivo de ontem."""
    return periodo.fim


# ------------------------------------------------------ primeira leva (19/11/2026)
def tentar_de_novo(acao, *, erros, tentativas: int = 3, espera: float = 60,
                   dormir=None, cancelar=lambda: False, ao_falhar=lambda n, e: None):
    """Roda `acao()`; em erro de `erros`, espera e tenta de novo, até `tentativas`.

    Nasceu para os saldos do ERP no fim do Buscar: o Chrome do app que não
    responde derrubava a leitura inteira dos pagamentos, que já estava feita
    (9 vezes em 18/11/2026). A leitura fica, e só os saldos são pedidos de novo.
    A espera é em fatias de 1 s, olhando `cancelar()`: o Parar sobe o último
    erro sem nova tentativa. Erro de outro tipo sobe na hora.
    """
    if dormir is None:
        import time
        dormir = time.sleep
    n = 0
    while True:
        n += 1
        try:
            return acao()
        except erros as e:
            ao_falhar(n, e)
            if n >= tentativas:
                raise
            for _ in range(int(espera)):
                if cancelar():
                    raise
                dormir(1)
            if cancelar():
                raise


def aviso_de_saldo_atrasado(segundos: float) -> str:
    """O aviso de quando os saldos só vieram numa nova tentativa (revisão de
    dinheiro, 19/11/2026): baixa desfeita ou título criado entre a lista e o
    saldo deixaria o a pagar de antes com o saldo de depois — aporte mínimo
    baixo. A lista não é relida sozinha; o dono é mandado reler."""
    minutos = max(1, int(round(segundos / 60)))
    return (f"os saldos do ERP foram lidos cerca de {minutos} min depois da lista dos "
            "pagamentos (a primeira tentativa falhou) — clique em «Reler só os "
            "lançamentos» antes de mandar aportes ou gerar o Excel do dia")


AVISO_SEM_SISTEMA = (
    "o Mais Controle não deu os saldos: a coluna do sistema ficou vazia e vale o saldo do "
    "banco lido hoje (Prova de saldos, Sicoob). Conta sem saldo do banco fica sem saldo, e "
    "sem aporte calculado, até você digitar. Para tentar só os saldos de novo, clique em "
    "Buscar com as mesmas datas")


# ------------------------------------------------- continuar de onde parou
#: Até quando a leitura que ficou sem saldos serve para continuar. Passou
#: disso, anexo trocado ou baixa feita no meio pesam mais que os 13 minutos.
VALIDADE_DA_GUARDADA_MIN = 30


@dataclass(frozen=True)
class LeituraGuardada:
    """Os pagamentos já lidos de uma busca que caiu DEPOIS deles (saldos ou
    nuvem). Só leitura completa vira uma destas: a interrompida, nunca."""
    periodo: object
    leitura: object
    pronta_em: object            # datetime do fim da leitura dos pagamentos


def guardada_que_serve(guardada, periodo, agora, adiantar_ate=None):
    """A `guardada` se dá para continuar dela, senão None: o mesmo período,
    do mesmo dia e com no máximo `VALIDADE_DA_GUARDADA_MIN` minutos. Relógio
    que voltou atrás também não serve."""
    if guardada is None or guardada.periodo != periodo:
        return None
    if getattr(guardada.leitura, "adiantar_ate", None) != adiantar_ate:
        return None                      # outro ATÉ futuro = outros boletos
    if guardada.pronta_em.date() != agora.date():
        return None
    idade = (agora - guardada.pronta_em).total_seconds()
    return guardada if 0 <= idade <= VALIDADE_DA_GUARDADA_MIN * 60 else None


def pergunta_continuar(guardada) -> str:
    return (f"Os pagamentos lidos às {guardada.pronta_em:%H:%M} estão guardados; só "
            "faltaram os saldos.\n\n"
            "Sim: continuar de onde parou (lê só os saldos).\n"
            "Não: ler tudo de novo.\n\n"
            f"O que mudou no Mais Controle depois das {guardada.pronta_em:%H:%M} não "
            "aparece se você continuar. Se alguém lançou, alterou ou baixou algum "
            "pagamento, escolha Não.")


def aviso_de_continuada(hora: str) -> str:
    return (f"os pagamentos são os lidos às {hora} (continuou de onde parou): o que mudou no "
            "Mais Controle depois disso não aparece — clique em «Reler só os lançamentos» "
            "antes de mandar aportes ou gerar o Excel do dia")


def recado_da_guardada(guardada) -> str:
    """No Registro, quando a busca cai com os pagamentos já lidos."""
    return (f"Os pagamentos já lidos ficaram guardados (das {guardada.pronta_em:%H:%M}). "
            "Clique de novo no mesmo botão, com as mesmas datas e sem fechar o app, para "
            f"continuar de onde parou; vale por {VALIDADE_DA_GUARDADA_MIN} minutos.")


def contas_ou_as_guardadas(ler, guardadas, *, erros, log=lambda msg: None):
    """(contas, vieram_das_guardadas) para o HTML das PF.

    A lista de contas do ERP era lida ANTES de tudo, só para saber quais são
    as contas — e a falha dela impedia o HTML (16 vezes em 16 e 18/11/2026).
    Havendo lista guardada (`contas_pf.json`), a falha do ERP usa a guardada,
    com o saldo em branco (saldo velho não se mostra) e o aviso no Registro.
    Sem lista guardada, ou erro que não é de `erros`, sobe como antes.
    """
    try:
        return ler(), False
    except erros as e:
        if not guardadas:
            raise
        log("[!] PF: não li a lista de contas do ERP agora "
            f"({type(e).__name__}); uso a lista guardada, sem saldo. Conta nova "
            "ou desativada hoje só aparece depois de «Buscar contas».")
        return [dict(c, saldo=None) for c in guardadas], True


#: Quantos dias para trás o "Em aberto até hoje" recua na primeira vez.
DIAS_EM_ABERTO = 7
ARQ_PREFERENCIAS_DO_DIA = "pagamentos_do_dia_preferencias.json"


def _dias_validos(dias) -> int:
    try:
        dias = int(dias)
    except (TypeError, ValueError):
        dias = DIAS_EM_ABERTO
    return max(1, min(dias, MAXIMO_DE_DIAS - 1))


def textos_em_aberto(hoje, dias) -> tuple[str, str]:
    """O DE/ATÉ do botão "Em aberto até hoje": de `dias` atrás até hoje.

    O dono deixa pagamentos para trás de propósito e recuava o DE à mão todo
    dia (19/11/2026). O período nunca passa do máximo do Buscar."""
    import datetime as _dt
    ini = hoje - _dt.timedelta(days=_dias_validos(dias))
    return f"{ini:{FORMATO_DATA}}", f"{hoje:{FORMATO_DATA}}"


def dias_a_lembrar(periodo, hoje) -> int | None:
    """Os dias a guardar para o próximo "Em aberto até hoje", ou None.

    Só de quem buscou até HOJE e recuou além da sugestão do app: a busca de
    um período antigo, ou a própria sugestão, não muda o que foi lembrado."""
    from conciliacao.models import sugerir_periodo
    if periodo.fim != hoje or periodo.inicio >= sugerir_periodo(hoje).inicio:
        return None
    return _dias_validos((hoje - periodo.inicio).days)


def _preferencias_do_dia(base) -> dict:
    import json
    try:
        dados = json.loads((base / ARQ_PREFERENCIAS_DO_DIA).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def ler_dias_em_aberto(base, chave: str = "dias_em_aberto") -> int:
    """`chave`: a aba PJ e a aba PF lembram cada uma o seu recuo."""
    dias = _preferencias_do_dia(base).get(chave)
    return _dias_validos(dias) if dias is not None else DIAS_EM_ABERTO


def gravar_dias_em_aberto(base, dias, chave: str = "dias_em_aberto") -> None:
    """Nunca levanta: é preferência de tela. A outra chave do arquivo fica."""
    import json
    dados = _preferencias_do_dia(base)
    dados[chave] = _dias_validos(dias)
    try:
        (base / ARQ_PREFERENCIAS_DO_DIA).write_text(json.dumps(dados), encoding="utf-8")
    except OSError:
        pass


# ------------------------------------------------- onde a leitura está
class Andamento:
    """O rodapé da leitura longa: "Etapa 2 de 7 · anexos e detalhes · 120 de
    287 · 1 min 20 s". Antes o texto era só "Lendo... 120/287", que voltava a
    zero a cada etapa e não dizia quanto faltava (23/12/2026).

    `texto()` é "" quando não há etapa correndo: aí vale o status de sempre."""

    def __init__(self, etapas, relogio=None):
        import time as _t
        self._etapas, self._relogio = tuple(etapas), relogio or _t.monotonic
        self._comeco, self._nome, self._feito = None, "", None

    def ligar(self, sim) -> None:
        self._comeco, self._nome, self._feito = (self._relogio() if sim else None), "", None

    def etapa(self, nome) -> None:
        self._nome, self._feito = nome, None

    def feito(self, quantos, total) -> None:
        self._feito = (quantos, total)

    def texto_livre(self, _texto) -> None:
        """Um status escrito à mão ("Lendo os saldos...") encerra a etapa."""
        self._nome, self._feito = "", None

    def texto(self) -> str:
        if self._comeco is None or not self._nome:
            return ""
        partes = []
        if self._nome in self._etapas:
            partes.append(f"Etapa {self._etapas.index(self._nome) + 1} de {len(self._etapas)}")
        partes.append(self._nome)
        if self._feito and self._feito[1]:
            partes.append(f"{self._feito[0]} de {self._feito[1]}")
        seg = int(self._relogio() - self._comeco)
        partes.append(f"{seg // 60} min {seg % 60:02d} s" if seg >= 60 else f"{seg} s")
        return " · ".join(partes)
