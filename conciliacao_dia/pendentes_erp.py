# -*- coding: utf-8 -*-
"""As "Conciliações Pendentes" no ERP: ler e conciliar.

Rotas medidas na tela `#/transactions/<conta>` em 23/12/2026 (a mesma
conciliação PELO OFX que se faz à mão, "Origem: Arquivo OFX"):

- `PATCH ofx-transactions` com `status=NOT_IMPORTED`: LEITURA, apesar do verbo;
- `POST ofx-transactions/copy-file`: o botão "Abrir último OFX";
- `POST import`: concilia UMA linha com UM título e dá a baixa nele.

O `import` mexe com dinheiro e não tem chave de idempotência. Por isso: um por
vez, lista e título relidos antes, baixa conferida depois, e **nunca se repete
um envio sem resposta** — o título fica no `conciliados.jsonl` como sem
confirmação e o app não o oferece de novo. A única repetição é a do 403 (o
servidor recusou o token antes de fazer qualquer coisa), com o outro token.
O registro é desta máquina: outra não sabe do envio sem confirmação daqui.

**O ERP confunde linhas iguais de contas diferentes** (medido em 23/12/2026):
o identificador que ele gera é data + valor + sequência, sem a conta. Dois
pagamentos iguais no mesmo dia em duas contas: conciliado o primeiro, o segundo
some das pendentes se o OFX da conta dele ainda não tinha sido aberto. Por isso
par com linha igual numa conta não lida fica retido (`segurar_iguais`), e o HTML
acusa o título pago que seguiu aberto (`a_reler`, `sumidas`).

Tudo roda na vaga do Anexar: os pedidos saem de dentro da página logada.
"""
from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass
from pathlib import Path

from erp import hosts

from . import pendentes_regras as regras

OFX = "https://8dxp002tyl.execute-api.us-east-1.amazonaws.com/prod/api"
ARQUIVO = "conciliados.jsonl"
POR_PAGINA = 50
#: Quantos HTML dos pagamentos e quantos dias de OFX se leem.
HTMLS, DIAS_DE_OFX = 8, 40
TENTATIVAS, ESPERA_MS, RELEITURAS = 12, 1500, 4

OK, FALHOU, INCERTO, PULADO = "ok", "falhou", "incerto", "pulado"

_JS_PEDIR = """async ({metodo, url, headers, corpo}) => {
  const fim = new AbortController();
  const t = setTimeout(() => fim.abort(), 60000);
  try {
    const o = {method: metodo, headers: Object.assign({}, headers), signal: fim.signal};
    if (corpo !== null) {
      o.headers['content-type'] = 'application/json';
      o.body = JSON.stringify(corpo);
    }
    const r = await fetch(url, o);
    let dado = null;
    try { dado = await r.json(); } catch (e) { dado = null; }
    return [r.status, dado];
  } catch (e) { return [0, String(e)]; } finally { clearTimeout(t); }
}"""


class ErpNaoRespondeu(RuntimeError):
    """Leitura que falhou ou veio incompleta."""


class RegistroIlegivel(RuntimeError):
    """O registro do que já foi enviado existe e não se lê."""


@dataclass(frozen=True)
class Resultado:
    par: regras.Par
    situacao: str
    motivo: str = ""


class Acesso:
    """Os pedidos, com os cabeçalhos certos. `pedir(metodo, url, headers,
    corpo) -> (status, dado)`; status 0 = sem resposta."""

    def __init__(self, pedir, cabecalhos: dict, outro_token):
        self._pedir = pedir
        self._cab = {k.lower(): v for k, v in cabecalhos.items()}
        self._outro_token = outro_token
        self._cab_ofx = None
        self.ou = self._cab.get("organization-unit-id") or ""
        self.usuario = self._cab.get("user-id") or ""
        if not self.ou or not self.usuario:
            raise ErpNaoRespondeu("não peguei a identificação do usuário no Mais Controle")

    def get(self, caminho: str):
        status, dado = self._pedir("GET", f"{hosts.LEGACY}/{caminho}", self._cab, None)
        if status != 200 or not isinstance(dado, dict):
            raise ErpNaoRespondeu(f"o ERP respondeu {status or 'nada'} ao ler um título")
        return dado

    def ofx(self, metodo: str, caminho: str, corpo: dict):
        """(status, dado). No 403 tenta UMA vez com o token do outro back-end
        e guarda o que serviu."""
        status, dado = self._pedir(metodo, f"{OFX}/{caminho}", self._cab_ofx or self._cab, corpo)
        if status == 403 and self._cab_ofx is None:
            outro = {**self._cab, **{k.lower(): v for k, v in self._outro_token().items()}}
            status, dado = self._pedir(metodo, f"{OFX}/{caminho}", outro, corpo)
            if status != 403:
                self._cab_ofx = outro
        return status, dado


def do_anexar(api, log=print) -> Acesso:
    """O acesso pela página do Anexar (`MCApi`), na thread da vaga."""
    if not api.capturar_credenciais(log):
        raise ErpNaoRespondeu("a tela de Pagamentos não abriu no Mais Controle")

    def pedir(metodo, url, headers, corpo):
        status, dado = api.page.evaluate(_JS_PEDIR, {"metodo": metodo, "url": url,
                                                     "headers": headers, "corpo": corpo})
        return status, dado

    def outro():
        if not api.garantir_credenciais_anexos(log):
            raise ErpNaoRespondeu("não peguei o segundo acesso do Mais Controle")
        return api._base_erp("")[1]
    return Acesso(pedir, api._base_legacy("")[1], outro)


# --------------------------------------------------------------- leitura

def pendentes(ac: Acesso, conta_id: str) -> list[dict]:
    corpo = {"ouId": ac.ou, "userId": ac.usuario, "accountId": conta_id,
             "status": "NOT_IMPORTED"}
    itens, pagina = [], 1
    while True:
        status, r = ac.ofx("PATCH", f"ofx-transactions?currentPage={pagina}&pageSize={POR_PAGINA}",
                           corpo)
        if status != 200 or not isinstance(r, dict) or not isinstance(r.get("items"), list):
            raise ErpNaoRespondeu(f"o ERP respondeu {status or 'nada'} ao ler as pendentes")
        itens += r["items"]
        total = r.get("totalFiltered")
        if not isinstance(total, int):
            raise ErpNaoRespondeu("o ERP não disse quantas pendentes há")
        if len(itens) >= total:
            return itens
        if len(r["items"]) < POR_PAGINA:
            raise ErpNaoRespondeu(f"o ERP entregou {len(itens)} de {total} pendentes")
        pagina += 1


def _titulo(ac: Acesso, parcela: str) -> dict:
    try:
        return {"parcela": ac.get(f"payable-installments/{parcela}"),
                "overview": ac.get(f"payable-installments/{parcela}/overview")}
    except ErpNaoRespondeu:
        return {}                              # sem leitura, a regra nega


def ler_conta(ac: Acesso, conta_id: str, parar=lambda: False,
              esperar=lambda ms: None) -> tuple[list, dict]:
    """(pendentes, {parcela: título}). Vazia, abre o último OFX (o botão da
    tela) e relê: o ERP copia em segundo plano e a lista demora a aparecer."""
    itens = pendentes(ac, conta_id)
    if not itens:
        status, _ = ac.ofx("POST", "ofx-transactions/copy-file",
                           {"ouId": ac.ou, "userId": ac.usuario, "accountId": conta_id})
        if not 200 <= status < 300:
            raise ErpNaoRespondeu(f"o ERP respondeu {status or 'nada'} ao abrir o último OFX")
        for _ in range(RELEITURAS):
            esperar(ESPERA_MS)
            itens = pendentes(ac, conta_id)
            if itens:
                break
    titulos = {}
    for it in itens:
        if (it["transaction"].get("amount") or 0) >= 0:
            continue
        for m in it.get("possibleMatches") or []:
            parc = m.get("installmentId")
            if parc and parc not in titulos and not parar():
                titulos[parc] = _titulo(ac, parc)
    return itens, titulos


def ler_parcelas(ac: Acesso, parcelas) -> dict:
    return {k: ac.get(f"payable-installments/{k}") for k in parcelas}


# -------------------------------------------------------------- gravação

def _anotar(pasta: Path, par, conta_id: str, situacao: str) -> None:
    linha = {"quando": f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}", "conta": conta_id,
             "parcela": par.parcela, "dia": par.dia, "centavos": par.centavos,
             "situacao": situacao}
    pasta.mkdir(parents=True, exist_ok=True)
    with open(pasta / ARQUIVO, "a", encoding="utf-8") as f:
        f.write(json.dumps(linha) + "\n")


def incertos(pasta) -> set[str]:
    """As parcelas cujo último envio ficou sem confirmação."""
    alvo = Path(pasta) / ARQUIVO
    if not alvo.exists():
        return set()
    ultimo = {}
    try:
        for linha in alvo.read_text(encoding="utf-8").splitlines():
            if linha.strip():
                d = json.loads(linha)
                ultimo[d["parcela"]] = d["situacao"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RegistroIlegivel(f"não li {ARQUIVO} ({e}): sem ele não sei o que já foi "
                               "enviado, e nada é conciliado") from None
    return {k for k, v in ultimo.items() if v in ("enviando", INCERTO)}


def _rateio_ficou(ac, parcela: str, antes: dict, esperar) -> bool:
    """O centro de custo do título, relido depois da baixa, é o de antes?"""
    for _ in range(TENTATIVAS):
        try:
            depois = ac.get(f"payable-installments/{parcela}/overview")
        except Exception:                                   # noqa: BLE001
            esperar(ESPERA_MS)
            continue
        return regras.mesmo_rateio(antes, {"overview": depois})
    return False


def _um(ac, conta_id, conta_nome, par, pasta, esperar) -> Resultado:
    presos = incertos(pasta)                        # relido: a tela pode estar velha
    item = sugestao = None
    for it in pendentes(ac, conta_id):
        t = it["transaction"]
        sugestao = next((m for m in it.get("possibleMatches") or []
                         if m.get("installmentId") == par.parcela), None)
        if (sugestao and (str(t["date"])[:10], regras.centavos(t["amount"])) == (
                par.dia, par.centavos) and regras.mesmo_historico(t.get("memo"), par.memo)):
            item = it
            break
    # Por último: conta, baixa e vencimento de AGORA, não de antes da lista.
    titulo = {"overview": ac.get(f"payable-installments/{par.parcela}/overview"),
              "parcela": ac.get(f"payable-installments/{par.parcela}")}
    porque = regras.recusa(sugestao or {"installmentId": par.parcela}, titulo, par.dia,
                           par.centavos, conta_nome, presos)
    if item is None and ("baixa" not in porque and "confirmação" not in porque):
        porque = "a linha não está mais pendente no ERP"
    if porque:
        return Resultado(par, PULADO, porque)
    try:
        corpo = regras.corpo_do_pedido(item, par.parcela, ou=ac.ou, conta_id=conta_id,
                                       usuario=ac.usuario, titulo=titulo)
    except regras.FormatoNaoPrevisto as e:
        return Resultado(par, PULADO, str(e))

    _anotar(pasta, par, conta_id, "enviando")       # antes: sem anotar, não envia
    status, motivo = 0, ""
    try:
        status, _ = ac.ofx("POST", "import", corpo)
    except Exception as e:                                  # noqa: BLE001
        motivo = f" ({type(e).__name__})"
    recusado = 400 <= status < 500 and status != 408
    depois = None
    for _ in range(2 if recusado else TENTATIVAS):
        try:
            esperar(ESPERA_MS)
            depois = ac.get(f"payable-installments/{par.parcela}")
        except Exception:                                   # noqa: BLE001
            continue
        if depois.get("paids"):
            break
    if regras.baixa_certa(depois, par.centavos, par.dia, conta_id):
        r = Resultado(par, OK)
        if regras.parcelado(titulo) and not _rateio_ficou(ac, par.parcela, titulo, esperar):
            r = Resultado(par, INCERTO, "baixado, mas não confirmei o centro de custo do "
                                        "título parcelado: confira no ERP")
    elif recusado and depois is not None and not depois.get("paids"):
        r = Resultado(par, FALHOU, f"o ERP recusou ({status}); nada foi gravado")
    elif depois and any((b.get("account") or {}).get("id") != conta_id
                        for b in depois.get("paids") or []):
        r = Resultado(par, INCERTO, "a baixa caiu em OUTRA CONTA: desfaça no ERP")
    elif depois and depois.get("paids"):
        r = Resultado(par, INCERTO, "a baixa saiu diferente do esperado: confira no ERP")
    else:
        r = Resultado(par, INCERTO, f"o ERP não confirmou{motivo}: confira no ERP antes de repetir")
    _anotar(pasta, par, conta_id, r.situacao)
    return r


def conciliar(ac: Acesso, conta_id: str, pares, pasta, *, conta_nome: str, esperar, parar=lambda: False,
              avisar=lambda r: None) -> list[Resultado]:
    """Concilia os pares de UMA conta, um por vez. Para no primeiro que
    falhar ou ficar sem confirmação; pulado não para."""
    pasta, saida = Path(pasta), []
    for par in pares:
        if parar():
            break
        r = _um(ac, conta_id, conta_nome, par, pasta, esperar)
        saida.append(r)
        avisar(r)
        if r.situacao in (FALHOU, INCERTO):
            break
    return saida


# -------------------------------------------------------------- arquivos

def _ofx_enviados(pasta_ofx):
    """[(erp_id, arquivo)] dos OFX que o app mandou ao ERP, os mais novos antes."""
    corte = f"{datetime.date.today() - datetime.timedelta(days=DIAS_DE_OFX):%Y-%m-%d}"
    saida = []
    for pasta in sorted(Path(pasta_ofx).glob("????-??-?? *"), reverse=True):
        if pasta.name[:10] >= corte:
            for arq in sorted((pasta / "para o ERP").glob("*.ofx")):
                saida.append((arq.stem.split(" ", 1)[-1], arq))
    return saida


def contas_com_ofx(pasta_ofx, todas: bool = False) -> set[str]:
    """As contas dos OFX importados no dia mais recente (`todas`: na janela
    inteira de dias)."""
    enviados = _ofx_enviados(pasta_ofx)
    if todas:
        return {i for i, _ in enviados}
    if not enviados:
        return set()
    dia = enviados[0][1].parent.parent.name[:10]
    return {i for i, a in enviados if a.parent.parent.name[:10] == dia}


def textos_ofx(pasta_ofx, conta_id: str) -> list[str]:
    return [a.read_text(encoding="cp1252", errors="replace")
            for i, a in _ofx_enviados(pasta_ofx) if i == conta_id]


def textos_html(pasta) -> list[str]:
    """Os HTML gerais dos pagamentos, o mais novo antes (os de PF têm outro
    formato e outro nome)."""
    achados = [a for a in Path(pasta).glob("pagamentos_*.html")
               if re.fullmatch(r"pagamentos_\d{4}-\d\d-\d\d_a_\d{4}-\d\d-\d\d", a.stem)]
    achados.sort(key=lambda a: a.stat().st_mtime, reverse=True)
    return [a.read_text(encoding="utf-8", errors="replace") for a in achados[:HTMLS]]
