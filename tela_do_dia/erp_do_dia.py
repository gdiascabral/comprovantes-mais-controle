# -*- coding: utf-8 -*-
"""Os saldos do ERP pela tela do dia — SEMPRE pelo Chrome do app.

Regra do dono (14/10/2026, `erp/sessao.py:215`): nada de `POST /users/login`
por HTTP, que derruba a sessão do Chrome. Dois caminhos, nenhum com login:

- central ligado: `SessaoApi.logar` devolve um `SessaoApi` cuja `_sessao`
  (a `erp.Sessao` por baixo) é a `SessaoPelaPagina` do porteiro
  (`conciliacao/erp/api.py:216-227`, `erp/sessao.py:219`). Ele NÃO devolve a
  `SessaoPelaPagina` em si. É o mesmo caminho do "Saldo de pagamentos";
- central desligado: a MESMA aba do robô que acabou de ler os pagamentos
  (`mc_api._fetch_json`, com os cabeçalhos do `prod-erp-api` capturados da
  tela de um lançamento). A paginação e o lote de saldos continuam os do
  `SessaoApi`: esta classe só troca o transporte, instalado como `_sessao`.

`acessos.json` estragado: `central_ligado` levanta `ErpErro` e a leitura para
(falha FECHADA). Nunca cai no login HTTP.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path

import util
from conciliacao.erp.api import SessaoApi
from conciliacao.errors import ErpError
from conciliacao.models import ErpAccount
from erp import sessao as erp_sessao
from erp.sessao import ErpErro, Sessao


class PedirPelaAba:
    """O que `SessaoApi._pedir` exige de uma `_sessao`: `pedir(url)` e os
    atributos `transporte` e `espera` (que ele escreve antes de pedir)."""

    def __init__(self, api, prazo_ms=None):
        self._api = api
        self._prazo = {"prazo_ms": prazo_ms} if prazo_ms else {}
        self.transporte = None      # `SessaoApi._pedir` escreve os dois
        self.espera = None

    def pedir(self, url: str):
        captura = getattr(self._api, "_req_anexos", None)
        if not captura:
            raise ErpError("o Chrome do app ainda não tem o acesso ao cadastro "
                           "de contas — busque de novo.")
        _base, cabecalhos = captura
        try:
            corpo = self._api._fetch_json(url, cabecalhos, **self._prazo)
        except Exception as e:      # rede, aba fechada, resposta que não é JSON
            raise ErpError("não consegui ler as contas pela aba do app "
                           f"({type(e).__name__}). Recarregue o Mais Controle "
                           "no Chrome do app e busque de novo.") from e
        if isinstance(corpo, dict) and corpo.get("__erro"):
            raise ErpError(f"o Mais Controle respondeu {corpo['__erro']} ao ler as "
                           "contas pela aba do app. Recarregue o Mais Controle no "
                           "Chrome do app e busque de novo.")
        return corpo


def _logar_pela_pagina(config, log=print):
    """Sessão do porteiro, SEM nunca cair no login HTTP.

    Não usa `SessaoApi.logar`: ele relê `central_ligado()` e, se o central
    sumiu entre a leitura de `ler_saldos` e a dele, cai em `POST /users/login`.
    Aqui `Sessao.logar("", "")` relê o central e, desligado, levanta
    `SessaoRecusada` (sem credencial, sem HTTP). Traduzido para `ErpError`.
    """
    try:
        interna = Sessao.logar("", "")
    except ErpErro as e:
        raise ErpError(str(e)) from e
    if not interna.jwt_token:
        erro = ErpError("o porteiro entrou sem 'jwtToken' — o contrato mudou.")
        erro.sessao = interna        # qual sessão guardada falhou (`ler_saldos`)
        raise erro
    return SessaoApi(token=interna.jwt_token, company_id=interna.company_id,
                     usuario=interna.usuario or "Chrome central",
                     empresa=interna.empresa, config=config, _sessao=interna)


RELOGIN = "  Saldos do ERP: a sessão do ERP tinha caído; entrei de novo e li os saldos."
SEGUNDA_TENTATIVA = "  Saldos do ERP: li os saldos na 2ª tentativa."


PELA_ABA_DO_ROBO = "  Saldos do ERP: li os saldos pela aba que já estava aberta."
#: Quanto esperar a aba do robô dizer que está viva antes de pedir por ela.
_PRAZO_ABA_VIVA_MS = 10_000
#: E cada pedido por ela: ERP que segura a conexão não prende a leitura.
_PRAZO_PEDIDO_MS = 60_000


def _ler_pela_aba(config, api, prazo_ms=None) -> list:
    sessao = SessaoApi(token="", company_id="", usuario="Chrome do app",
                       empresa=None, config=config, _sessao=PedirPelaAba(api, prazo_ms))
    return sessao.contas(ativas=True)


def _contas_pela_aba_do_robo(config, api, diag) -> list:
    """As contas pela aba que acabou de ler os pagamentos, ou [] se não der.

    O que caiu em 30/11 (duas vezes) e 04/12/2026 foi ABRIR outra aba no
    Chrome central; a dos pagamentos estava viva, logada e com os cabeçalhos
    do `prod-erp-api`. Sem esses cabeçalhos não se tenta: capturá-los navega.
    A aba congelada prende o `evaluate` para sempre, por isso a pergunta com
    prazo (o `wait_for_function` estoura) vem antes."""
    if not getattr(api, "_req_anexos", None):
        return []
    try:
        pagina = getattr(api, "page", None)
        if pagina is not None:
            pagina.wait_for_function("() => true", timeout=_PRAZO_ABA_VIVA_MS)
        contas = _ler_pela_aba(config, api, _PRAZO_PEDIDO_MS)
    except Exception as e:                                    # noqa: BLE001
        diag(f"Saldos do ERP: a aba dos pagamentos também não leu "
             f"({type(e).__name__}: {e})")
        return []
    # Uma ou outra conta sem saldo é "não lido", como pela sessão central. Sem
    # NENHUM saldo, o lote não respondeu: segue para a tentativa seguinte.
    if not any(c.balance is not None for c in contas):
        diag("Saldos do ERP: a aba dos pagamentos não trouxe nenhum saldo")
        return []
    return contas


def _reentrou(sessao) -> bool:
    """A `SessaoPelaPagina` por baixo entrou no ERP (login principal)?"""
    interna = getattr(sessao, "_sessao", None)
    perguntar = getattr(interna, "reentrou", None)
    try:
        return bool(perguntar()) if callable(perguntar) else False
    except Exception:
        return False


def _diag_padrao(msg: str) -> None:
    try:
        import util
        util.log("tela_do_dia.erp_do_dia").info(msg)
    except Exception:
        pass


def ler_saldos(config, api, *, central_ligado=None, logar=None, esquecer=None,
               log=print, diag=None, aba_primeiro=False):
    """Contas ativas com saldo, só pelo Chrome do app.

    Erro do ERP vira `ErpError`, nunca saldo zero. Conta sem saldo no lote
    sai com `balance=None` ("não lido"). Com `acessos.json` estragado,
    `central_ligado` levanta `ErpErro` (a classe do pacote `erp/`, não a
    `ErpError` da conciliação) e a leitura para antes de tocar `api` ou login.

    Central ligado: erro do ERP na 1ª leitura descarta a sessão central
    guardada (`erp.sessao.esquecer_central`), tenta a aba dos pagamentos, que
    já está aberta (04/12/2026), e só então abre outra, UMA vez. Prova ao
    vivo 21 e 22/10/2026: quando o Chrome do app precisa logar no ERP na
    mesma rodada, a sessão guardada fica com a autenticação velha e a
    leitura caía; com a sessão já aberta, passava. Se a 2ª também falhar, sobe
    o erro dela, com o motivo real.

    Registro (28/10/2026): quando a sessão tinha caído e o relogin resolveu
    (o login principal dentro da `SessaoPelaPagina`, ou a 2ª tentativa), a
    linha é `RELOGIN`, em português; o erro cru da 1ª vai ao diagnóstico.

    `aba_primeiro` (as telas do dia, 23/12/2026): a aba que ACABOU de ler os
    pagamentos vem antes de abrir outra. Abrir a outra falhava quase todo dia
    e custava ~2 minutos de espera até cair nesta mesma aba.
    """
    central_ligado = central_ligado or erp_sessao.central_ligado
    logar = logar or _logar_pela_pagina
    esquecer = esquecer or erp_sessao.esquecer_central
    diag = diag or _diag_padrao
    if central_ligado():
        if aba_primeiro:
            contas = _contas_pela_aba_do_robo(config, api, diag)
            if contas:
                log(PELA_ABA_DO_ROBO)
                return contas
        sessao = None
        try:
            sessao = logar(config, log=log)
            contas = sessao.contas(ativas=True)
            if _reentrou(sessao):
                log(RELOGIN)
        except (ErpError, ErpErro) as e:
            diag(f"Saldos do ERP: 1ª leitura pelo Chrome central falhou "
                 f"({type(e).__name__}: {e}); abrindo uma nova e lendo de novo")
            # Só a que FALHOU: a guardada pode já ser outra, recriada por
            # outra aba, e essa não cai.
            falhou = (getattr(sessao, "_sessao", None) if sessao is not None
                      else getattr(e, "sessao", None))
            esquecer("principal", falhou)
            contas = _contas_pela_aba_do_robo(config, api, diag)
            if contas:
                log(PELA_ABA_DO_ROBO)
                return contas
            nova = logar(config, log=log)
            contas = nova.contas(ativas=True)
            # Só diz que entrou de novo quando houve relogin DE FATO.
            log(RELOGIN if _reentrou(nova) else SEGUNDA_TENTATIVA)
    else:
        if not getattr(api, "_req_anexos", None) and not api.garantir_credenciais_anexos(log):
            raise ErpError("não consegui o acesso do Chrome do app ao cadastro de "
                           "contas. Abra um lançamento qualquer no Chrome do app e "
                           "busque de novo.")
        contas = _ler_pela_aba(config, api)
    if not contas:
        raise ErpError("o ERP não devolveu nenhuma conta bancária.")
    return contas


# ------------------------------------------- a lista de contas lida hoje
#: Só o cadastro das contas (id, nome, banco, número), NUNCA o saldo.
ARQ_CONTAS_DO_DIA = "contas_do_dia.json"
_CAMPOS_DA_CONTA = ("id", "name", "bank_code", "agency", "account_number")


def guardar_contas(contas, pasta, hoje: _dt.date) -> None:
    """Guarda a lista de contas de uma leitura boa (Prova, PF, Controle de
    aportes ou Buscar), para o Buscar do mesmo dia que não conseguir os saldos."""
    destino = Path(pasta) / ARQ_CONTAS_DO_DIA
    dados = {"data": hoje.isoformat(),
             "contas": [{k: getattr(c, k) for k in _CAMPOS_DA_CONTA} for c in contas]}
    temp = destino.with_name(destino.name + ".tmp")
    try:
        temp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, destino)
    finally:
        temp.unlink(missing_ok=True)


def contas_de_hoje(pasta, hoje: _dt.date) -> list[ErpAccount]:
    """As contas guardadas HOJE, todas com `balance=None` ("não lido"): o
    saldo do sistema de antes não vale, e o do banco vem dos arquivos do dia
    (dono, 30/11 e 04/12/2026). Ausente, de outro dia ou estragado = []."""
    try:
        dados = json.loads((Path(pasta) / ARQ_CONTAS_DO_DIA).read_text(encoding="utf-8"))
        if dados["data"] != hoje.isoformat():
            return []
        contas = [ErpAccount(**{k: c[k] for k in _CAMPOS_DA_CONTA}) for c in dados["contas"]]
        return contas if all(c.id and c.name for c in contas) else []
    except (OSError, ValueError, KeyError, TypeError):
        return []


def ler_e_guardar(config, api, *, log=print):
    """`ler_saldos` e, dando certo, a lista de contas guardada para o dia.
    Falha ao guardar vai ao diagnóstico e não derruba a leitura."""
    contas = ler_saldos(config, api, log=log, aba_primeiro=True)
    try:
        guardar_contas(contas, util.pasta_base(), _dt.date.today())
    except Exception as e:                                    # noqa: BLE001
        _diag_padrao(f"não guardei a lista de contas do dia ({e!r})")
    return contas
