# -*- coding: utf-8 -*-
"""A leitura do dia da Remessa, sem tela — para a aba "Pagamentos do dia".

Quem sabe o que VAI SAIR e o que está BLOQUEADO é a apuração da Remessa:
`confirmacao.remontar` (que é quem chama `relatorio.montar_registros`, com os
mesmos argumentos da janela "Confirmar o que entra") +
`confirmacao.analisar_remessa` + `confirmacao.grupos_da_confirmacao`.
Reescrever uma delas seria a segunda régua que diverge da primeira. Aqui só se
ORQUESTRA, na mesma ordem do `PagamentosDiaFrame._t_buscar` /
`_juntar_entradas` / `_baixar_textos` / `_t_apurar`, com o ERP, a nuvem, o
disco e os leitores (QR, PDF, OCR) entrando por parâmetro.

Diferença deliberada para o frame: lá as contas são as que a pessoa MARCOU; aqui
é `conta_entra` (por padrão `relatorio.conta_entra`), que é o mesmo critério
com que o frame nasce marcando (`ignorada` desmarcada). Já pagos ficam de fora,
como no frame com "incluir pagos" desligado.

**Só leitura.** Nada reserva NSA, nada registra remessa: a análise da remessa
é a mesma da janela "Confirmar o que entra" (só pergunta "já saiu?").

**Parar no meio não monta nada** (a mesma regra do `_t_apurar`): leitura de
anexos pela metade transforma o boleto dentro da NF em Pix do cadastro. E o
"pare" visto UMA vez vale até o fim (`_Parada`): o frame pergunta ao Event de
novo depois dos downloads, e um Event limpo nesse meio-tempo deixaria passar
uma leitura pela metade com cara de inteira. Aqui, `interrompida=True` vem
sempre com `entradas`, `resultado`, `analise` = None e `grupos` vazio.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import (boletos_somados, confirmacao, html_pf, ia_do_dia, ocr_boleto, parcelas, qr_pix,
               relatorio)


@dataclass
class LeituraDosPagamentos:
    periodo: tuple
    lancamentos: list = field(default_factory=list)
    anexos: dict = field(default_factory=dict)
    overviews: dict = field(default_factory=dict)
    participantes: dict = field(default_factory=dict)
    entradas: "confirmacao.Entradas | None" = None
    resultado: "relatorio.Resultado | None" = None
    analise: "confirmacao.AnaliseRemessa | None" = None
    grupos: list = field(default_factory=list)
    avisos: list = field(default_factory=list)
    interrompida: bool = False
    #: Ids dos lançamentos que mudaram no ERP entre a lista e o fim da
    #: leitura dos anexos (`alterados_durante_a_leitura`). Vai com a leitura
    #: para a Remessa/Retorno (`receber_apuracao`), que remonta por conta própria.
    alterados: set = field(default_factory=set)
    #: Segundos de cada etapa, na ordem em que rodaram (`_Cronometro`). A
    #: leitura que deu certo nao deixava rastro de quanto demorou (19/11/2026).
    tempos: dict = field(default_factory=dict)
    #: Uma frase com as leituras por IA da geração (feitas, do cache, falhas,
    #: custo estimado); vazia quando a IA está desligada ou nada foi para ela.
    ia_resumo: str = ""
    #: "HH:MM" quando a tela CONTINUOU de uma busca que caiu nos saldos (a
    #: lista é dessa hora, não de agora); vazio na leitura normal.
    lida_as: str = ""
    #: Aba PF: contas PESSOA FISICA / MOURA DANTAS com título a pagar no
    #: período que NÃO estão na lista de contas do ERP (`contas_conhecidas`)
    #: e entraram mesmo assim (dono, 17/12/2026). O HTML marca as linhas delas.
    contas_fora_da_lista: list = field(default_factory=list)

    #: Ids dos lançamentos de DEPOIS do período que entraram adiantados
    #: (`separar_adiantados`); vazio sem `adiantar_ate`.
    adiantados: set = field(default_factory=set)
    adiantar_ate: object = None                 # date, quando adiantou
    #: A lista veio só com os em aberto: não há já pagos em `lancamentos`.
    so_abertos: bool = False


class _Cronometro:
    """Fecha uma etapa por vez: `etapa(nome)` guarda o tempo desde a anterior."""

    def __init__(self, tempos: dict, relogio):
        self._tempos, self._relogio, self._desde = tempos, relogio, relogio()

    def etapa(self, nome: str) -> None:
        agora = self._relogio()
        self._tempos[nome] = self._tempos.get(nome, 0) + (agora - self._desde)
        self._desde = agora


def resumo_dos_tempos(tempos: dict) -> str:
    """"lista 3 s · anexos e detalhes 41 s · ..." para o Registro e o diagnostico."""
    def dur(seg):
        seg = int(round(seg))
        return f"{seg // 60} min {seg % 60:02d} s" if seg >= 60 else f"{seg} s"
    return " · ".join(f"{nome} {dur(seg)}" for nome, seg in (tempos or {}).items())

class ProvaDosAbertos:
    """`type=PENDING` traz o título pago EM PARTE? Em 23/12/2026 a lista dos
    em aberto foi igual à completa (287 = 287), mas nenhum daqueles estava pago
    em parte. Um que faltasse sumiria calado do dia; por isso, até haver prova,
    a releitura do fim continua pedindo a lista COMPLETA e compara:

    - um pago em parte que está nas duas listas prova: a releitura também
      passa a pedir só os em aberto;
    - um que falta na rápida desmente: a leitura completa volta a valer;
    - período sem nenhum pago em parte não diz nada, e a próxima confere.

    O resultado fica num arquivo ao lado do app. Sem ele, ou estragado = sem
    prova. `caminho` None (teste) não grava."""

    ARQUIVO = "leitura_em_aberto.json"

    def __init__(self, pasta=None):
        self._arq = Path(pasta) / self.ARQUIVO if pasta else None
        self.estado = ""                         # "" | "provado" | "desmentido"
        try:
            lido = json.loads(self._arq.read_text(encoding="utf-8"))["estado"]
            self.estado = lido if lido in ("provado", "desmentido") else ""
        except (AttributeError, OSError, ValueError, KeyError, TypeError):
            pass

    @property
    def rapida(self) -> bool:
        return self.estado != "desmentido"

    @property
    def provada(self) -> bool:
        return self.estado == "provado"

    def comparar(self, da_rapida, da_completa) -> list:
        """Os pagos em parte que a rápida não trouxe; guarda a conclusão."""
        tinha = {str(i.get("id")): bool(i.get("sumOfPaidValues")) for i in da_rapida}
        abertos = [i for i in da_completa if not i.get("paid")]
        faltam = [i for i in abertos if i.get("sumOfPaidValues") and str(i.get("id")) not in tinha]
        if faltam:
            self._guardar("desmentido")
        elif any(tinha.values()) and all(str(i.get("id")) in tinha for i in abertos):
            # Só prova o que JÁ era parcial na lista rápida (o que foi pago em
            # parte durante a leitura não diz nada) e sem nenhum aberto a menos.
            self._guardar("provado")
        return faltam

    def _guardar(self, estado) -> None:
        self.estado = estado
        if self._arq is None:
            return
        try:
            self._arq.write_text(json.dumps({"estado": estado}), encoding="utf-8")
        except OSError:
            pass                                 # sem gravar, a próxima confere de novo


#: As etapas da leitura, na ordem, para a tela dizer "etapa 2 de 7".
ETAPAS = ("lista", "anexos e detalhes", "contatos", "baixar e ler anexos",
          "conferir a lista", "parcelas", "apurar")


#: Um período de pelo menos tantos dias com menos de tantos lançamentos é
#: suspeito: em 18 e 21/12/2026 duas buscas de um mês voltaram com 0 e 2
#: lançamentos (o normal era ~2.300) e saíram como "ok", caladas.
DIAS_PARA_ESTRANHAR, MINIMO_ESPERADO = 7, 5


def lista_curta(quantos, ini, fim, so_abertos=False) -> str:
    """O aviso da lista que voltou curta demais para o período ("" = normal)."""
    dias = (fim - ini).days + 1
    if dias < DIAS_PARA_ESTRANHAR or quantos >= MINIMO_ESPERADO:
        return ""
    return (f"LISTA SUSPEITA: o Mais Controle devolveu só {quantos} lançamento(s) "
            f"{'em aberto ' if so_abertos else ''}em {dias} dias. Confira na tela de "
            "Pagamentos do ERP antes de usar esta leitura; se houver mais, busque de novo")


def separar_adiantados(lancamentos, anexos, fim) -> tuple[list, set, int]:
    """`(ficam, ids_adiantados, fora)`: os lançamentos com vencimento depois
    de `fim` só ficam quando se pagam por código de barras (dono, 29/10/2026:
    "pegar só os boletos" dos dias seguintes — guia e conta de consumo
    também). Quem decide é `relatorio.tipo_de_pagamento`, a MESMA régua da
    planilha: boleto anexado ganha; sem anexo, a forma do lançamento. Pix,
    transferência e débito automático ficam de fora (`fora` conta quantos).
    Sem data de vencimento fica, como no `filtrar_periodo`."""
    ficam, adiantados, fora = [], set(), 0
    for item in lancamentos:
        venc = relatorio.data_do_item(item)
        if venc is None or venc <= fim:
            ficam.append(item)
            continue
        files = anexos.get(str(item.get("tradePayableId")), ()) or ()
        if relatorio.tipo_de_pagamento(item, files) == "Boleto":
            ficam.append(item)
            adiantados.add(str(item.get("id") or ""))
        else:
            fora += 1
    return ficam, adiantados, fora


class _Parada:
    """O `cancelar` de quem chama, com memória: depois do primeiro True,
    devolve True para sempre. Vai também para a API (`anexos_de_titulos`,
    `listar_overviews`), que param no meio e devolvem o que leram."""

    def __init__(self, cancelar):
        self._cancelar, self.pedida = cancelar, False

    def __call__(self) -> bool:
        if not self.pedida and self._cancelar():
            self.pedida = True
        return self.pedida


#: Foto que não é aviso "PAGAR PARA" também tem o texto lido por OCR (dono,
#: 26/11/2026): o print do pedido traz centro de custo, fornecedor e valor, e
#: sem o texto a linha saía "valor/fornecedor ? (anexo sem texto)". Texto de
#: OCR só CONFIRMA (valor inteiro, nome, quadra/lote): a linha digitável de
#: foto continua de fora (`_linhas_dos_anexos` só varre PDF).
OCR_DAS_FOTOS = True


# Cópia de `PagamentosDiaFrame._anexos_a_ler` / `_baixar_textos`
# (pagamentos_frame.py), sem a fila da tela: duplicação temporária e
# declarada. Quando o branch que mexe no frame entrar, o frame passa a chamar
# estas duas (e `ler_pagamentos`) em vez das cópias dele.
def anexos_a_ler(selecionados, anexos) -> list[tuple[str, bool, bool]]:
    """[(downloadUrl, é_pdf, ler_texto)] sem repetição — `_anexos_a_ler`.

    PDF sempre entra, com texto. Foto entra sempre (é dela que sai o QR do
    Pix), mas só tem o texto lido (OCR) quando é aviso "PAGAR PARA"."""
    vistos, urls = set(), []
    for item in selecionados:
        for f in anexos.get(str(item.get("tradePayableId"))) or []:
            url = f.get("downloadUrl")
            if not url or url in vistos:
                continue
            pdf = relatorio.eh_pdf(f)
            aviso = bool(relatorio._PAGAR_PARA.search(relatorio._rotulo(f)))
            if pdf or aviso or relatorio._e_imagem(f):
                vistos.add(url)
                urls.append((url, pdf, pdf or aviso))
    return urls


#: Prazos estourados SEGUIDOS (`MCApi.estourou_prazo`) para desistir dos
#: anexos que faltam. Cada prazo custa `mc_api.PRAZO_ANEXO_MS` (60 s), e com o
#: servidor calado em todos, 67 anexos dariam ~67 min — o Parar só é olhado
#: entre um anexo e outro. Os que sobram viram "anexo não lido" (15/12/2026).
PRAZOS_PARA_DESISTIR = 3


def desistir_do_resto(alvos, a_partir, nao_lidos, log) -> None:
    """Põe em `nao_lidos` as URLs de `alvos[a_partir:]` e avisa no log."""
    resto = [url for url, _pdf, _ler in alvos[a_partir:]]
    nao_lidos.update(resto)
    log(f"  [!] O Mais Controle não respondeu a {PRAZOS_PARA_DESISTIR} anexos "
        f"seguidos — desisti dos {len(resto)} que faltavam. Eles saem como "
        "anexo não lido; rode de novo mais tarde.")


def baixar_textos(baixar, alvos, *, log=print, progresso=lambda f, t: None,
                  cancelar=lambda: False, estourou_prazo=lambda: False,
                  ler_qr=qr_pix.ler,
                  texto_pdf=relatorio.texto_de_pdf,
                  ocr_pdf=ocr_boleto.texto_ocr_pdf,
                  ocr_imagem=ocr_boleto.texto_ocr_imagem, brutos_ia=None):
    """({url: texto}, {urls por OCR}, {urls não lidas}, {url: [Pix]}) — `_baixar_textos`.

    Download que levanta ou devolve nada vira anexo NÃO LIDO (a linha sai
    "ATENÇÃO — anexo não lido"), nunca "sem texto". O QR é lido em todo anexo
    baixado; o OCR só no que veio sem camada de texto.

    `cancelar()` True para no próximo anexo e devolve o que leu até ali: quem
    chama tem de perguntar de novo (ou usar `ler_pagamentos`, que lembra).

    `brutos_ia` (um dict, só quando a leitura por IA está ligada): recebe
    `{url: (bytes, é_pdf)}` do que não tem camada de texto — PDF sem texto e
    foto que não é aviso. Só guarda; quem decide o que vai à IA é
    `ia_do_dia.selecionar`.
    """
    textos, urls_ocr, nao_lidos, qrs = {}, set(), set(), {}
    sem_texto, total, prazos = 0, len(alvos), 0
    if alvos:
        log(f"\nBaixando e lendo {total} anexo(s) para o cruzamento...")
    for i, (url, eh_pdf, ler_texto) in enumerate(alvos, 1):
        if cancelar():
            log("Interrompido a pedido — a leitura dos anexos ficou incompleta.")
            break
        try:
            dados = baixar(url)
        except Exception as e:                               # noqa: BLE001
            log(f"  [!] não consegui baixar um anexo: {e}")
            dados = None
        prazos = prazos + 1 if (not dados and estourou_prazo()) else 0
        if not dados:
            nao_lidos.add(url)
            progresso(i, total)
            if prazos >= PRAZOS_PARA_DESISTIR:
                desistir_do_resto(alvos, i, nao_lidos, log)
                progresso(total, total)
                break
            continue
        codigos = ler_qr(dados, eh_pdf)
        if codigos:
            qrs[url] = codigos
        if not ler_texto:
            if brutos_ia is not None and not eh_pdf:
                brutos_ia[url] = (dados, False)
            if not eh_pdf and OCR_DAS_FOTOS:
                # Dono, 26/11/2026: o print do pedido no WhatsApp ("CC,
                # fornecedor, valor") tem de entrar na conferência. O OCR da
                # foto já era feito na escolha da IA e jogado fora; aqui ele
                # vira texto do anexo. Foto sem texto fica como antes (fora
                # de `textos`), para não virar "anexo sem texto" à toa.
                texto = ocr_imagem(dados) or ""
                if texto.strip():
                    textos[url] = texto
                    urls_ocr.add(url)
            progresso(i, total)
            continue
        texto = texto_pdf(dados) if eh_pdf else ""
        if not texto.strip():
            if brutos_ia is not None and eh_pdf:
                brutos_ia[url] = (dados, True)
            texto = ocr_pdf(dados, log) if eh_pdf else ocr_imagem(dados)
            if texto.strip():
                urls_ocr.add(url)
        textos[url] = texto
        if not texto.strip():
            sem_texto += 1
        progresso(i, total)
    if urls_ocr:
        log(f"  {len(urls_ocr)} anexo(s) sem texto lidos por OCR.")
    if sem_texto:
        log(f"  {sem_texto} anexo(s) que nem o OCR conseguiu ler — "
            "esses não dá para cruzar.")
    if qrs:
        log(f"  {len(qrs)} anexo(s) com QR Code Pix lido.")
    return textos, urls_ocr, nao_lidos, qrs


def titulos_a_dividir(resultado, lancamentos) -> list[str]:
    """Os `tradePayableId` das linhas que o relatório marcou "vários boletos
    no título" — os ÚNICOS candidatos a dividir, e os únicos cujo título se lê
    no ERP. Sem repetição, em ordem."""
    titulo_de = {str(i.get("id")): str(i.get("tradePayableId") or "")
                 for i in lancamentos or () if i.get("id")}
    saida: dict[str, None] = {}
    for registros in (resultado.contas or {}).values():
        for reg in registros:
            if reg.get("status") == boletos_somados.STATUS_VARIOS:
                tpid = titulo_de.get(str(reg.get("id") or ""), "")
                if tpid:
                    saida[tpid] = None
    return list(saida)


def titulo_no_erp(api, tpid: str) -> dict | None:
    """O título INTEIRO no ERP (`numberOfInstallments`, `installments[]`,
    `totalValue`…), ou None. Só leitura, de dentro da página do Chrome do app
    (`_base_legacy` + `_fetch_json`, os mesmos da `mc_api`) — nunca login
    HTTP por fora.

    Endereço a confirmar na prova ao vivo: `GET <legacy>/trade-payables/<id>`,
    o mesmo que `guias/lancar.py` já lê (pelo transporte do porteiro) para
    pegar `installments`/`account` do título. Aqui ainda não foi medido pela
    sessão da `mc_api`. Resposta de erro (`__erro`), vazia ou que não é
    objeto vira None, e o título fica sem dados (não divide)."""
    url, headers = api._base_legacy(f"trade-payables/{tpid}")
    j = api._fetch_json(url, headers)
    if not isinstance(j, dict) or not j or j.get("__erro"):
        return None
    return j


def ler_titulos_no_erp(api, tpids, log=print, cancelar=lambda: False,
                       consequencia="os boletos dele não são divididos") -> dict:
    """`{tpid: título}` dos que leram. Falha fechada: o título que não leu
    (erro, vazio, exceção) fica de fora, e por isso NÃO divide — com aviso
    no log. `cancelar()` é consultado antes de cada título: o "Parar" para
    a fila ali (quem chama marca a leitura como interrompida)."""
    lidos = {}
    for tpid in tpids:
        if cancelar():
            break
        try:
            titulo = titulo_no_erp(api, tpid)
        except Exception as e:                               # noqa: BLE001
            titulo, motivo = None, str(e)
        else:
            motivo = "resposta vazia ou com erro"
        if titulo is None:
            log(f"não li o título {tpid} no ERP ({motivo}): {consequencia}")
            continue
        lidos[tpid] = titulo
    return lidos


def datas_das_autorizacoes(api, titulos, anexos, textos, log=print) -> dict:
    """`{tradePayableId: [dia]}` em que subiu cada arquivo de autorização de
    pagamento, só dos títulos parcelados com alguma parcela PAGA — é só ali que a
    data decide (`parcelas.autorizacao_vale`: a parcela seguinte aceita só
    autorização enviada depois do pagamento da anterior). Falha fechada: o
    anexo cuja data não se leu fica de fora (conta a menos), e o título sem
    data nenhuma não entra (a seguinte continua segurando)."""
    ler = getattr(api, "data_do_anexo", None)
    if ler is None:
        return {}
    datas = {}
    for tpid, titulo in (titulos or {}).items():
        parcelas_do_titulo = (titulo or {}).get("installments") or []
        if not any(isinstance(p, dict) and p.get("paid") for p in parcelas_do_titulo):
            continue
        lidas = []
        for f in (anexos or {}).get(str(tpid)) or []:
            if not relatorio.eh_autorizacao(f, textos):
                continue
            try:
                dia = ler(f.get("downloadUrl") or "")
            except Exception as e:                           # noqa: BLE001
                log(f"não li a data de uma autorização ({e}): a parcela segue segurada")
                dia = None
            if dia is not None:
                lidas.append(dia)
        if lidas:
            datas[str(tpid)] = sorted(lidas)
    return datas


#: O que, mudando no ERP no meio da leitura, muda o que a linha paga.
_CAMPOS_QUE_PAGAM = ("remainingValue", "sumOfPaidValues", "plannedDate", "paid",
                     "paidTo", "paidToBankAccount", "documentNumber", "description",
                     "tradePayablePaymentMethod")


def _assinatura(item: dict) -> tuple:
    conta = item.get("tradePayableAccount")
    conta = conta.get("name") if isinstance(conta, dict) else conta
    return tuple(item.get(c) for c in _CAMPOS_QUE_PAGAM) + (conta,)


def alterados_durante_a_leitura(antes, depois) -> tuple[list, set, list, list]:
    """(lançamentos de agora, ids alterados, os que saíram, os que entraram).

    Caso de 05/11/2026 (dono, 06/11): a lista foi lida às 15:29:30, no meio
    de alguém criar e corrigir títulos, e os anexos foram lidos depois — a
    linha saiu com o valor e o vencimento da lista e o recibo novo. A lista é
    relida no FIM da leitura dos anexos; o lançamento que mudou vem na versão
    de agora (a mesma dos anexos lidos) e com o id em `alterados`, para sair
    em ATENÇÃO; o que sumiu do período (data mudou, excluído) sai da apuração
    e volta em `sairam`, para o aviso; o que só existe na lista de agora
    (criado no meio) não tem anexo lido e volta em `entraram`, só para o
    aviso. Nada mudou = os mesmos itens de antes."""
    agora = {str(i.get("id")): i for i in depois or () if i.get("id")}
    atuais, alterados, sairam = [], set(), []
    for item in antes:
        ident = str(item.get("id"))
        novo = agora.get(ident)
        if novo is None:
            sairam.append(item)
            continue
        if _assinatura(novo) != _assinatura(item):
            alterados.add(ident)
            atuais.append(novo)
        else:
            atuais.append(item)
    vistos = {str(i.get("id")) for i in antes}
    entraram = [i for ident, i in agora.items() if ident not in vistos]
    return atuais, alterados, sairam, entraram


def contas_fora_da_lista(lancamentos, conhecidas) -> list[str]:
    """As contas da aba PF (PESSOA FISICA / MOURA DANTAS) com lançamento A
    PAGAR que não estão em `conhecidas`, sem repetir, em ordem alfabética."""
    sabidas = {relatorio.chave(c) for c in conhecidas or ()}
    a_pagar, _pagos = relatorio.separar_pagos(list(lancamentos or ()))
    return html_pf.contas_da_aba(
        n for n in (relatorio.nome_da_conta(i) for i in a_pagar)
        if relatorio.chave(n) not in sabidas)


def ler_pagamentos(api, ini, fim, *, abrir_historico, carregar_mapas,
                   cadastro_reembolso=None, regras_fornecedor=None, destacar=(),
                   conta_entra=relatorio.conta_entra, log=print,
                   progresso=lambda f, t: None, cancelar=lambda: False,
                   contas_escolhidas=None, relogio=time.monotonic, ia=None,
                   contas_conhecidas=None, contas_bloqueadas=(),
                   adiantar_ate=None, prova_abertos=None,
                   na_etapa=lambda nome: None, **leitores) -> LeituraDosPagamentos:
    """Busca, lê os anexos e apura como a Remessa, de `ini` a `fim` (date).

    `adiantar_ate` (date depois de `fim`) lê também os vencimentos até ele,
    mas deles só o que se paga por código de barras (`separar_adiantados`),
    antes de ler detalhe e anexo de quem sai. `leitura.periodo` continua
    `(ini, fim)`: o dia de trabalho não muda.

    `na_etapa(nome)` avisa o começo de cada uma das `ETAPAS`.

    `prova_abertos` (`ProvaDosAbertos`, as telas do dia, 23/12/2026): a lista
    pede só o que está em aberto, e com ela os anexos e os detalhes; a
    releitura do fim só quando já se provou que nada falta nela. Os já pagos não
    vêm em `leitura.lancamentos`. O que foi pago NO MEIO some da segunda
    lista e cai em `sairam`: fora da apuração, com aviso.

    `api` é a `mc_api` da sessão do Chrome do app (`anx.garantir_sessao()`);
    `abrir_historico`/`carregar_mapas` são os do `analisar_remessa`;
    `leitores` (`ler_qr`, `texto_pdf`, `ocr_pdf`, `ocr_imagem`) vão para
    `baixar_textos`. `ia` (`ia_do_dia.IaDoDia`, ou None = desligada, o padrão)
    lê por IA os anexos escritos à mão que o OCR não leu (spec de 19/11/2026,
    parte 3): as linhas saem no máximo "Olhe"; falha da IA é "Não li". Erro da API antes dos anexos (credenciais, lista)
    propaga; Contatos que falham viram aviso, como no frame.

    Devolve `interrompida=True` — e nada apurado — se `cancelar()` disse True
    em QUALQUER momento.

    Com `contas_escolhidas` (aba PF), a lista de anexos e o detalhe so sao
    pedidos para o que VAI SER PAGO nessas contas (19/11/2026): antes vinham
    os da empresa inteira, pagos inclusive, e so depois se filtrava. Sem
    `contas_escolhidas` nada muda: a Remessa/Retorno e o HTML de pessoa fisica
    recebem `leitura.anexos`/`overviews` e leem os das outras contas.

    `contas_conhecidas` (aba PF) = TODAS as contas da aba que a lista de contas
    do ERP trouxe, marcadas ou não. Título a pagar de conta PESSOA FISICA ou
    MOURA DANTAS que não está nela entra junto com as escolhidas, com aviso
    (`contas_fora_da_lista`): a lista de contas do ERP esconde a conta em que
    o usuário do app está bloqueado, e a de contas a pagar não (17/12/2026:
    duas Sanesc sumiram do HTML caladas). A desmarcada pelo dono continua fora.

    `contas_bloqueadas` (aba PF, 18/12/2026): contas da aba que o app guarda
    na lista mesmo o ERP as escondendo (`pf_na_tela.adotar_bloqueadas`).
    Entram como as escolhidas, sem o alerta, mas o título delas sem detalhe
    (`/overview`) continua NÃO LIDO, como o da conta fora da lista.
    """
    leitura = LeituraDosPagamentos(periodo=(ini, fim))
    crono = _Cronometro(leitura.tempos, relogio)
    cancelar = _Parada(cancelar)
    # Aba PF (12/11/2026): só as contas marcadas, e todas elas — inclusive a
    # "APENAS LANÇAMENTO", que a régua das PJ ignora.
    escolhidas = (frozenset(relatorio.chave(c) for c in contas_escolhidas)
                  if contas_escolhidas is not None else None)
    if escolhidas is not None:
        conta_entra = lambda nome: relatorio.chave(nome) in escolhidas  # noqa: E731
    if not api.capturar_credenciais(log):
        raise RuntimeError("A tela de Pagamentos não carregou a lista no Chrome.")
    ate = adiantar_ate if adiantar_ate and adiantar_ate > fim else fim
    # Só passa o parâmetro quando pedido: a api de quem não o conhece segue valendo.
    so_abertos = prova_abertos is not None and prova_abertos.rapida
    da_lista = {"so_abertos": True} if so_abertos else {}
    na_etapa("lista")
    leitura.so_abertos = so_abertos
    brutos = api.listar_a_pagar(f"{ini:%Y-%m-%d}", f"{ate:%Y-%m-%d}", log=log, **da_lista)
    leitura.lancamentos = relatorio.filtrar_periodo(brutos, ini, ate, log=log)
    if escolhidas is not None and contas_conhecidas is not None:
        leitura.contas_fora_da_lista = contas_fora_da_lista(
            leitura.lancamentos, contas_conhecidas)
        if leitura.contas_fora_da_lista:
            escolhidas = escolhidas | {relatorio.chave(c) for c in leitura.contas_fora_da_lista}
            for c in leitura.contas_fora_da_lista:
                leitura.avisos.append(
                    f"a conta «{c}» tem lançamento a pagar e está fora da lista de "
                    "contas (o ERP não a mostra para este usuário — bloqueado nela?): "
                    "os lançamentos dela entraram no HTML; confira")
    crono.etapa("lista")
    if ate > fim:
        leitura.adiantar_ate = ate
    if not leitura.lancamentos:
        aviso = lista_curta(0, ini, fim, so_abertos)
        if aviso:
            leitura.avisos.append(aviso)
        leitura.resultado = relatorio.Resultado(contas={}, omitidos=[])
        return leitura
    aviso = lista_curta(len(leitura.lancamentos), ini, fim, so_abertos)
    if aviso:
        leitura.avisos.append(aviso)

    pedir = leitura.lancamentos
    if escolhidas is not None:
        pedir, _ = relatorio.separar_pagos(
            [i for i in pedir if conta_entra(relatorio.nome_da_conta(i))])
        fora = len(leitura.lancamentos) - len(pedir)
        if fora:
            log(f"  {fora} lançamento(s) já pago(s) ou de outra conta: "
                "sem anexo nem detalhe pedidos.")
    na_etapa("anexos e detalhes")
    titulos = sorted({str(i.get("tradePayableId")) for i in pedir
                      if i.get("tradePayableId")})
    if not api._req_anexos:
        api.capturar_credenciais_anexos(leitura.lancamentos[0].get("id"))
    leitura.anexos = api.anexos_de_titulos(titulos, log=log, progresso=progresso,
                                           cancelar=cancelar)
    recusados = set()
    if ate > fim:
        if cancelar():
            # Anexos pela metade: boleto sem anexo lido sairia como Pix.
            leitura.interrompida = True
            return leitura
        antes = {str(i.get("id")) for i in leitura.lancamentos}
        leitura.lancamentos, leitura.adiantados, fora = separar_adiantados(
            leitura.lancamentos, leitura.anexos, fim)
        recusados = antes - {str(i.get("id")) for i in leitura.lancamentos}
        log(f"  Adiantados: {len(leitura.adiantados)} de código de barras com vencimento "
            f"até {ate:%d/%m}; {fora} de Pix/transferência dos dias seguintes ficaram de fora.")
        if not leitura.lancamentos:
            leitura.resultado = relatorio.Resultado(contas={}, omitidos=[])
            return leitura
    ids = [str(i.get("id")) for i in pedir
           if i.get("id") and str(i.get("id")) not in recusados]
    leitura.overviews = api.listar_overviews(ids, log=log, progresso=progresso,
                                             cancelar=cancelar)
    crono.etapa("anexos e detalhes")
    na_etapa("contatos")
    try:
        leitura.participantes = api.listar_participantes(log=log)
    except Exception as e:                                   # noqa: BLE001
        leitura.participantes = {}
        leitura.avisos.append(f"não li o cadastro de Contatos ({e}): o Pix por "
                              "telefone, e-mail ou chave aleatória fica de fora da remessa")
    crono.etapa("contatos")
    if cancelar():
        leitura.interrompida = True
        return leitura

    selecionados = [i for i in leitura.lancamentos
                    if conta_entra(relatorio.nome_da_conta(i))]
    a_pagar, _pagos = relatorio.separar_pagos(selecionados)
    na_etapa("baixar e ler anexos")
    brutos_ia = {} if ia is not None else None
    textos, urls_ocr, nao_lidos, qrs = baixar_textos(
        api.baixar_anexo, anexos_a_ler(a_pagar, leitura.anexos), log=log,
        progresso=progresso, cancelar=cancelar, brutos_ia=brutos_ia,
        estourou_prazo=getattr(api, "estourou_prazo", lambda: False), **leitores)
    crono.etapa("baixar e ler anexos")
    if cancelar():
        leitura.interrompida = True
        return leitura

    leituras_ia = {}
    if ia is not None and brutos_ia:
        leituras_ia = ia_do_dia.ler_candidatos(
            ia, ia_do_dia.selecionar(a_pagar, leitura.anexos, textos, brutos_ia,
                                     ocr_imagem=leitores.get(
                                         "ocr_imagem", ocr_boleto.texto_ocr_imagem),
                                     qr_pix=qrs),
            log=log, cancelar=cancelar)
        # TODOS os lançamentos lidos do período (pagos e a pagar, de qualquer
        # conta) por OC: o papel dividido só se confirma quando os da OC são
        # exatamente o grupo do papel (revisão de dinheiro, 26/11/2026). Sem o
        # detalhe de algum lançamento (aba PF), a OC dele é incerta e nada se
        # confirma.
        ids_por_oc: dict[str, set] = {}
        for i in leitura.lancamentos:
            ov = (leitura.overviews or {}).get(str(i.get("id")))
            oc_i = relatorio.achar_oc(
                i, leitura.anexos.get(str(i.get("tradePayableId"))) or [], "", ov)
            if oc_i:
                ids_por_oc.setdefault(ia_do_dia._so_digitos(oc_i), set()).add(str(i.get("id")))
        # Só com os em aberto não se sabe se a OC tem uma parte já paga:
        # incerta, e o papel dividido fica em "Olhe".
        sem_detalhe = so_abertos or any(str(i.get("id")) not in (leitura.overviews or {})
                          for i in leitura.lancamentos)
        ia_do_dia.anotar_papeis(leituras_ia, a_pagar, ids_por_oc=ids_por_oc,
                                oc_incerta=sem_detalhe)
        leitura.ia_resumo = ia.resumo()
        crono.etapa("leitura por IA")
        if cancelar():
            leitura.interrompida = True
            return leitura
    # A lista de novo, DEPOIS dos anexos: o que mudou no meio não sai APTO.
    # Erro aqui propaga, como o da primeira lista: sem a releitura não há
    # prova de que nada mudou.
    # A comparação é sobre a lista INTEIRA (o HTML de pessoa física e a
    # Remessa/Retorno usam `leitura.lancamentos`), e é ela que passa a valer.
    na_etapa("conferir a lista")
    if so_abertos and not prova_abertos.provada:
        log("  Conferindo com a lista completa (só até provar que a rápida traz os pagos em "
            "parte)...")
        da_lista = {}
    de_novo = relatorio.filtrar_periodo(
        api.listar_a_pagar(f"{ini:%Y-%m-%d}", f"{ate:%Y-%m-%d}", log=log, **da_lista),
        ini, ate, log=log)
    if so_abertos:
        if not da_lista:
            faltaram = prova_abertos.comparar(leitura.lancamentos, [
                i for i in de_novo if str(i.get("id")) not in recusados])
            if faltaram:
                leitura.avisos.append(
                    f"FALTAM {len(faltaram)} título(s) pago(s) em parte que a leitura rápida não "
                    "trouxe — busque de novo antes de pagar: a próxima leitura já é a completa")
        de_novo, _ = relatorio.separar_pagos(de_novo)
    # Os dos dias seguintes que não são de código de barras já ficaram de
    # fora: não são "novos criados durante a leitura".
    de_novo = [i for i in de_novo if str(i.get("id")) not in recusados]
    leitura.lancamentos, alterados, sairam, entraram = alterados_durante_a_leitura(
        leitura.lancamentos, de_novo)
    leitura.alterados = alterados
    selecionados = [i for i in leitura.lancamentos
                    if conta_entra(relatorio.nome_da_conta(i))]
    a_pagar, _pagos = relatorio.separar_pagos(selecionados)
    crono.etapa("conferir a lista")
    # O que virou "a pagar" no meio (baixa desfeita, conta trocada) nao teve a
    # lista de anexos pedida: e titulo NAO LIDO, nunca "sem anexo".
    # Pelo título E pelo id (revisão de dinheiro, 19/11/2026): a parcela que
    # entrou no meio num título já pedido fica sem o detalhe dela, e é nele
    # que mora a observação "PAGAR PARA".
    pedidos, com_detalhe = set(titulos), set(ids)
    sem_pedir = {str(i.get("tradePayableId")) for i in a_pagar
                 if i.get("tradePayableId")
                 and (str(i.get("tradePayableId")) not in pedidos
                      or str(i.get("id")) not in com_detalhe)}
    # Conta fora da lista (revisão de dinheiro, 17/12/2026): o ERP pode
    # recusar o detalhe de título de conta em que o usuário está bloqueado, e
    # `listar_overviews` descarta a falha calado — sem o detalhe some a
    # observação "PAGAR PARA". Pedido e não voltou = título NÃO LIDO.
    fora = {relatorio.chave(c) for c in
            list(leitura.contas_fora_da_lista) + list(contas_bloqueadas or ())}
    sem_pedir |= {str(i.get("tradePayableId")) for i in a_pagar
                  if fora and i.get("tradePayableId")
                  and relatorio.chave(relatorio.nome_da_conta(i)) in fora
                  and str(i.get("id")) not in (leitura.overviews or {})}
    if alterados:
        leitura.avisos.append(
            f"{len(alterados)} lançamento(s) alterado(s) no ERP durante a leitura — "
            "saem em ATENÇÃO; busque de novo antes de pagar")
    if sairam:
        nomes = ", ".join(f"{i.get('paidTo') or '?'} {relatorio.brl(relatorio.valor_do_item(i))}"
                          for i in sairam[:5])
        leitura.avisos.append(
            f"{len(sairam)} lançamento(s) saiu(saíram) do período durante a leitura "
            f"({'pago, ' if so_abertos else ''}vencimento mudou ou foi excluído) "
            f"e ficaram de fora: {nomes}")
    if entraram:
        leitura.avisos.append(
            f"{len(entraram)} lançamento(s) novo(s) criado(s) no ERP durante a leitura "
            "não entraram nesta apuração — busque de novo")

    entradas = confirmacao.Entradas(
        selecionados=a_pagar, anexos=leitura.anexos, overviews=leitura.overviews,
        textos=textos, urls_ocr=urls_ocr, cadastro_reembolso=cadastro_reembolso,
        regras_fornecedor=regras_fornecedor or {}, participantes=leitura.participantes,
        periodo=(ini, fim), anexos_nao_lidos=nao_lidos, qr_pix=qrs,
        titulos_nao_lidos=set(getattr(api, "titulos_sem_leitura", ()) or ()) | sem_pedir,
        # A tela nova divide o lançamento cujos boletos somam exato
        # (`boletos_somados`); a Remessa/Retorno, lendo sozinha, não.
        dividir_boletos=True,
        alterados_na_leitura=alterados, contas_escolhidas=escolhidas,
        leituras_ia=leituras_ia,
        adiantar_de=fim if leitura.adiantados else None)
    na_etapa("parcelas")
    # Sem título lido nada divide, e as linhas candidatas continuam com o
    # status "vários boletos": é por ele que se sabe QUAIS títulos ler.
    entradas.titulos_erp = ler_titulos_no_erp(
        api, titulos_a_dividir(confirmacao.remontar(entradas), a_pagar), log=log,
        cancelar=cancelar)
    if cancelar():
        # Parou no meio dos títulos: nada apurado, nada dividido pela metade.
        leitura.interrompida = True
        return leitura
    # Parte 2 da spec de 19/11/2026: o número da parcela sai do título
    # inteiro. O que já foi lido para dividir boletos não é lido de novo.
    parcelados = parcelas.titulos_parcelados(a_pagar)
    ja_lidos = {t: v for t, v in entradas.titulos_erp.items() if t in set(parcelados)}
    entradas.parcelas_erp = {**ja_lidos, **ler_titulos_no_erp(
        api, [t for t in parcelados if t not in ja_lidos], log=log, cancelar=cancelar,
        consequencia="o número da parcela não aparece no HTML")}
    entradas.datas_autorizacao = datas_das_autorizacoes(
        api, entradas.parcelas_erp, leitura.anexos, textos, log=log)
    crono.etapa("parcelas")
    if cancelar():
        leitura.interrompida = True
        return leitura
    na_etapa("apurar")
    leitura.entradas = entradas
    leitura.resultado = confirmacao.remontar(entradas)
    leitura.avisos.extend(boletos_somados.avisos(leitura.resultado))
    leitura.analise = confirmacao.analisar_remessa(
        leitura.resultado.contas, leitura.participantes,
        carregar_mapas=carregar_mapas, abrir_historico=abrir_historico)
    aviso = confirmacao.aviso_de_anexos_nao_lidos(nao_lidos)
    if aviso:
        leitura.avisos.insert(0, aviso)
    leitura.avisos.extend(leitura.analise.avisos)
    leitura.grupos = confirmacao.grupos_da_confirmacao(
        leitura.resultado, leitura.analise, a_pagar, destacar=destacar,
        fornecedores=entradas.regras_fornecedor)
    crono.etapa("apurar")
    return leitura
