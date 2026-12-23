# -*- coding: utf-8 -*-
"""O que a aba lê da nuvem a cada Buscar — sem tela, com dublês no teste.

Nuvem que não responde (sem sessão, rede, tabela não aplicada) devolve
`erro` e uma conferência VAZIA, sem pendentes: a tela volta a ser a da
entrega 1 e trava liberar/editar/à mão/agendar (falha fechada). ERP ou
registro de remessas mudos só tiram PROVAS: os agendados aparecem, nenhum
pré-marcado por eles.

Retorno "ok" só vale como prova se o envio for DESTE agendamento: a remessa
tem de ter sido gerada no dia do agendado ou depois. Remessa antiga do mesmo
lançamento, ou envio sem data comparável, não prova nada.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from . import agendados as ag
from .conferencia import Conferencia


@dataclass
class LidoDaNuvem:
    conferencia: Conferencia
    agendados_hoje: list = field(default_factory=list)
    pendentes: list = field(default_factory=list)    # [(Agendado, Situacao, Resposta|None)]
    nomes_curtos: dict = field(default_factory=dict)
    lista_anterior: list = field(default_factory=list)
    erro: str = ""
    #: Respondidos "Pago" com o título ainda aberto (`agendados.pagos_sem_baixa`).
    pagos_sem_baixa: list = field(default_factory=list)
    avisos: list = field(default_factory=list)
    #: Hora (HH:MM) da leitura do ERP desta busca; a tela a põe ("" = sem).
    lido_em: str = ""
    #: agendado_id → hora da leitura de onde veio a situação, quando ela foi
    #: REAPROVEITADA numa releitura sem ERP ("" = hora desconhecida).
    provas_de: dict = field(default_factory=dict)
    #: O que a situação usou, guardado para o "Autenticar no banco" refazê-la
    #: com a prova do banco (`com_provas_do_banco`): lancamento_id → título
    #: relido, agendado_id → envio da remessa, e se o ERP foi relido.
    titulos: dict = field(default_factory=dict)
    envios: dict = field(default_factory=dict)
    relido: bool = False
    #: lancamento_id → o que o `/overview` disse do título ausente da
    #: releitura (True existe noutra data, False excluído; sem chave = não
    #: perguntado). Ver `agendados.situacao(existe=)`.
    existe: dict = field(default_factory=dict)


def _envio_deste_agendamento(envio, agendado):
    """O envio só vale se a remessa saiu no dia do agendado ou depois."""
    gerado = getattr(envio, "gerado_em", None)
    if envio is None or gerado is None:
        return None
    try:
        dia = (gerado.astimezone() if gerado.tzinfo else gerado).date()
        return envio if dia >= agendado.dia else None
    except (AttributeError, TypeError, ValueError):
        return None


def ler(nuvem, dia, hoje, *, api=None, registro=None, log=print,
        recem_lidos=(), em_aberto=()) -> LidoDaNuvem:
    """`recem_lidos`: os lançamentos que a leitura desta MESMA busca acabou de
    trazer. O agendado que está neles não é relido no ERP (23/12/2026: as
    janelas custavam mais de 2 min); só os que faltam, quase sempre já pagos.
    `em_aberto`: os títulos da leitura que está na tela, mesmo a guardada, para
    achar o respondido "Pago" que segue sem baixa."""
    if nuvem is None:
        return LidoDaNuvem(Conferencia(), erro="sem sessão na nuvem — entre de novo no app")
    try:
        conf = Conferencia.da_nuvem(nuvem.decisoes_do_dia(dia), nuvem.pagamentos_a_mao(dia))
        de_hoje = [ag.Agendado.de_linha(x) for x in nuvem.agendados_do_dia(dia)]
        abertos = [ag.Agendado.de_linha(x) for x in nuvem.agendados_em_aberto()]
        respostas = [ag.Resposta.de_linha(x) for x in nuvem.respostas([a.id for a in abertos])]
        nomes, anterior = nuvem.nomes_curtos(), nuvem.lista_anterior(dia)
        sem_baixa = ag.ler_pagos_sem_baixa(nuvem, em_aberto)
    except Exception as e:                                   # noqa: BLE001
        return LidoDaNuvem(Conferencia(), erro=f"não li a nuvem ({e})")
    ultimas = ag.ultima_resposta(respostas)
    pend = ag.pendentes(abertos, respostas)
    avisos, titulos, relido, existe = [], {}, False, {}
    agora = {str(i.get("id")): i for i in recem_lidos or () if i.get("id")}
    conhecidos = {a.lancamento_id: agora[a.lancamento_id] for a in pend
                  if a.lancamento_id and a.lancamento_id in agora}
    janelas = ag.janelas_de_releitura([a for a in pend if a.lancamento_id not in conhecidos])
    if janelas and api is not None:
        try:
            # Janelas curtas, uma em volta de cada data (medido em
            # 05/11/2026: a janela única de ~70 dias levava minutos por
            # página). Uma que falha derruba a releitura inteira: título
            # ausente só significa algo quando TODAS foram lidas.
            for ini, fim in janelas:
                itens = api.listar_a_pagar(f"{ini:%Y-%m-%d}", f"{fim:%Y-%m-%d}", log=log) or ()
                titulos.update({str(i.get("id")): i for i in itens if i.get("id")})
            titulos.update(conhecidos)
            relido = True
        except Exception as e:                               # noqa: BLE001
            titulos = {}
            avisos.append(f"não reli os títulos agendados no ERP ({e}): nada foi pré-marcado")
    elif conhecidos and not janelas:
        titulos, relido = dict(conhecidos), True
    elif janelas:
        avisos.append("sem a sessão do ERP: os títulos agendados não foram relidos")
    faltam = sorted({a.lancamento_id for a in pend if a.lancamento_id
                     and a.lancamento_id not in titulos}) if relido else []
    if faltam and hasattr(api, "existem"):
        # "Sumiu" só com o 404 do ERP; existir noutra data é "vencimento mudou".
        try:
            existe = api.existem(faltam, log=log) or {}
        except Exception as e:                               # noqa: BLE001
            avisos.append(f"não confirmei no ERP os títulos ausentes da releitura ({e})")
    envios = {}
    refs = [a.lancamento_id for a in pend if a.lancamento_id]
    if refs and registro is not None:
        try:
            _por_id, envios = registro.envios_em_lote([], refs)
        except Exception as e:                               # noqa: BLE001
            envios = {}
            avisos.append(f"não perguntei os retornos do banco ({e})")
    linhas, envios_de = [], {}
    for a in pend:
        envio = _envio_deste_agendamento((envios.get(a.lancamento_id) or (None,))[0], a)
        envios_de[a.id] = envio
        try:
            sit = ag.situacao(a, titulos.get(a.lancamento_id), envio,
                              relido=relido or not a.lancamento_id,
                              existe=existe.get(a.lancamento_id))
        except Exception as e:                               # noqa: BLE001
            sit = ag.Situacao("atencao", "não consegui ler o título no ERP — responda")
            avisos.append(f"título {a.lancamento_id or a.alvo} ilegível no ERP ({e}): sem pré-marca")
        linhas.append((a, sit, ultimas.get(a.id)))
    return LidoDaNuvem(conf, de_hoje, linhas, nomes, anterior, "", sem_baixa, avisos,
                       titulos=titulos, envios=envios_de, relido=relido, existe=existe)


def com_provas_do_banco(lido: LidoDaNuvem, autenticacoes: dict) -> LidoDaNuvem:
    """Os pendentes de novo, com a prova do "Autenticar no banco" como
    `prova_extra` (`autenticar.autenticar` → {agendado_id: Autenticacao}).
    A situação é refeita pela MESMA `agendados.situacao`, com o título e o
    envio desta leitura: a prova do banco nunca vence "sumiu" nem "mudou".
    Quando ela não prova, o que o banco disse vai junto da frase."""
    linhas = []
    for a, sit, r in lido.pendentes:
        aut = autenticacoes.get(a.id)
        if aut is None:
            linhas.append((a, sit, r))
            continue
        try:
            nova = ag.situacao(a, lido.titulos.get(a.lancamento_id), lido.envios.get(a.id),
                               relido=lido.relido or not a.lancamento_id,
                               prova_extra=aut.prova,
                               existe=lido.existe.get(a.lancamento_id))
        except Exception:                                    # noqa: BLE001
            nova = sit
        if not nova.pre_marca and aut.nota:
            nova = ag.Situacao(nova.tag, f"{nova.frase} · banco: {aut.nota}", False, nova.prova)
        linhas.append((a, nova, r))
    return replace(lido, pendentes=linhas)
