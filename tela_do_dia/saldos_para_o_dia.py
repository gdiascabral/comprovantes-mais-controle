# -*- coding: utf-8 -*-
"""O saldo que a Prova de saldos leu vale para o Pagamentos do dia.

Pedido do dono (16/11/2026): "quando fizer a prova de saldo, grave e já deixe
salvo para o pagamentos do dia — adianta um processo". A Prova já faz o login
do Sicoob e lê o QR de cada Inter; o Pagamentos do dia pedia o login do
Sicoob de novo (Reler Sicoob) e o Inter era digitado.

Nada de arquivo novo: a Prova grava nos MESMOS arquivos do dia que já
existiam —

- Sicoob: `<pasta do dia>/DD MM - saldos do sicoob.json` (`saldo_sicoob`), o
  que o "Reler Sicoob" grava e o Buscar lê; havendo leitura de hoje, o Buscar
  não abre o Chrome do Sicoob.
- Inter: `<pasta do dia>/DD MM - saldos do inter.json` (`autenticar_inter`),
  o que o "Autenticar no banco" grava. O Pagamentos do dia passa a pôr esse
  saldo na coluna do banco das linhas do Inter (`aplicar_lidos`).
- Caixa (30/11/2026): `<pasta do dia>/DD MM - saldos da caixa.json`, no
  mesmo formato do Inter, pelo CNPJ da empresa (a régua da Prova).

**Vale o último saldo do banco lido no dia, sem prazo** (dono, 30/11/2026):
nunca o do ERP, que pode estar sem uma baixa ou um recebimento.

**Leitura que falhou nunca apaga leitura boa** do mesmo dia: a conta que a
Prova não conseguiu ler fica com o saldo que já estava no arquivo (por
outra Prova ou pelo Reler Sicoob). A mais nova lida vence. O digitado na tela
(o ajuste) continua valendo sobre o lido, como sempre (`saldos.LinhaSaldo`).
"""
from __future__ import annotations

import datetime as _dt
import json
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace

from . import prova_saldos as ps
from . import saldo_sicoob as ss

#: De onde veio o saldo do Inter no arquivo do dia (o Autenticar grava "tela"
#: ou "extrato", que é por onde o `inter_saldo` leu).
VIA_PROVA = "prova de saldos"


# --------------------------------------------------------------- Sicoob
def juntar_sicoob(antes, lidos: dict, numeros: dict, data: _dt.date):
    """`LeituraSicoob` do dia com o que a Prova leu por cima do que já havia.

    `antes`: a leitura do arquivo (ou None); `lidos`: {dígitos: ps.Leitura}
    da Prova; `numeros`: {dígitos: número como o cadastro escreve}. A conta
    lida pela Prova troca o saldo; a que falhou só entra se o arquivo não
    tinha saldo dela (aí leva o porquê, como o Reler Sicoob faria)."""
    contas = dict(antes.contas) if antes is not None and antes.data == data else {}
    for dig, lido in lidos.items():
        numero = numeros.get(dig) or dig
        if (lido.saldo is not None and lido.lido_em is not None
                and lido.lido_em.date() == data):
            contas[dig] = ss.SaldoLido(numero, lido.saldo, lido.lido_em, "")
        elif contas.get(dig) is None or contas[dig].saldo is None:
            contas[dig] = ss.SaldoLido(numero, None, None, lido.motivo or ps.NAO_LIDO)
    return ss.LeituraSicoob(data, contas)


# ---------------------------------------------------------------- Inter
def inter_para_gravar(contas, inter: dict, data: _dt.date | None = None):
    """({chave: lido}, {chave: número}) no formato de
    `autenticar_inter.gravar_saldos` — só as contas do Inter lidas."""
    lidos, numeros = {}, {}
    for c in contas:
        if c.banco != ps.INTER or c.motivo or not c.apelido:
            continue
        chave = ps.chave_inter(c.apelido)
        lido = inter.get(chave)
        if lido is None or lido.saldo is None or lido.lido_em is None:
            continue
        if data is not None and lido.lido_em.date() != data:
            continue
        lidos[chave] = SimpleNamespace(saldo=lido.saldo, lido_em=lido.lido_em,
                                       imagem=lido.imagem, via=VIA_PROVA)
        numeros[chave] = c.numero
    return lidos, numeros


def ler_inter(arquivo, data: _dt.date) -> dict:
    """{chave do login: (saldo, lido_em, número conferido)} lidos HOJE; arquivo ausente, de
    outro dia ou estragado = {}. Estragado nunca vira saldo."""
    try:
        dados = json.loads(Path(arquivo).read_text(encoding="utf-8"))
        if not isinstance(dados, dict) or dados.get("data") != data.isoformat():
            return {}
        saida = {}
        for chave, c in (dados.get("contas") or {}).items():
            saldo = Decimal(str(c["saldo"]))
            lido_em = _dt.datetime.fromisoformat(c["lido_em"])
            if saldo.is_finite() and lido_em.date() == data:
                saida[str(chave)] = (saldo, lido_em, ps.digitos(c.get("numero") or "").lstrip("0"))
        return saida
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
        return {}


def caixa_para_gravar(contas, caixa: dict, data: _dt.date | None = None):
    """({CNPJ: lido}, {CNPJ: número da conta no ERP}) no formato de
    `autenticar_inter.gravar_saldos` — só as contas da Caixa lidas."""
    lidos, numeros = {}, {}
    for c in contas:
        if c.banco != ps.CAIXA or c.motivo or not c.documento:
            continue
        lido = (caixa or {}).get(c.documento)
        if lido is None or lido.saldo is None or lido.lido_em is None:
            continue
        if data is not None and lido.lido_em.date() != data:
            continue
        lidos[c.documento] = SimpleNamespace(saldo=lido.saldo, lido_em=lido.lido_em,
                                             imagem=lido.imagem, via=VIA_PROVA)
        numeros[c.documento] = c.numero
    return lidos, numeros


def caminho_da_caixa(raiz_saida, data: _dt.date) -> Path:
    from . import dia_de_trabalho as ddt
    return ddt.pasta_do_dia(raiz_saida, data) / f"{data:%d %m} - saldos da caixa.json"


#: O formato do arquivo da Caixa é o mesmo do Inter (data, contas → saldo,
#: lido_em, número); só a chave muda (o CNPJ da empresa, em vez do login).
ler_caixa = ler_inter


def _chave(c) -> str:
    if c.banco == ps.INTER:
        return ps.chave_inter(c.apelido) if c.apelido else ""
    if c.banco == ps.CAIXA:
        return c.documento
    return ""


def aplicar_lidos(linhas, contas, lidos: dict) -> list:
    """O último saldo do banco lido HOJE na coluna do banco das linhas do
    Inter e da Caixa.

    Dono, 30/11/2026: "todas as contas têm que usar o último saldo bancário
    lido do dia, nunca o saldo do ERP — o saldo real é sempre o do banco; no
    ERP pode estar faltando alguma baixa/recebimento". Por isso NÃO há prazo:
    a trava de 2 h de 16/11/2026 deixava a linha "banco não lido" e o aporte
    caía no saldo do sistema. Quem quer o saldo de agora roda a Prova de novo.

    `contas`: as `ContaDaProva` do painel (a mesma régua da Prova); `lidos`:
    {chave: (saldo, lido_em, número)}, Inter pela `chave_inter(apelido)` e
    Caixa pelo CNPJ. Linha que já tem banco lido (Sicoob) não é tocada; linha
    sem leitura fica como estava. Número da conta conferida diferente do da
    linha (os dois preenchidos) não entra: a linha diz qual foi lida."""
    por_linha = {c.linha: c for c in contas
                 if c.banco in (ps.INTER, ps.CAIXA) and not c.motivo and _chave(c)}
    saida = []
    for ln in linhas:
        c = por_linha.get(ln.linha)
        lido = lidos.get((c.banco, _chave(c))) if c is not None else None
        if lido is None or ln.banco is not None:
            saida.append(ln)
            continue
        saldo, lido_em, numero = lido
        da_linha = ps.digitos(c.numero).lstrip("0")
        if numero and da_linha and numero != da_linha:
            nome = ps.NOME_DO_BANCO.get(c.banco, c.banco)
            saida.append(replace(ln, nota_banco=(
                f"{nome}: o saldo lido é da conta {numero}, não da {da_linha} — digite")))
        else:
            saida.append(replace(ln, banco=saldo, nota_banco="",
                                 banco_lido_em=f"{lido_em:%H:%M}"))
    return saida


def aplicar_inter(linhas, contas, lidos: dict) -> list:
    """Só o Inter (`lidos` pela `chave_inter`). Ver `aplicar_lidos`."""
    return aplicar_lidos(linhas, contas, {(ps.INTER, k): v for k, v in lidos.items()})


# ------------------------------------------------- a Prova grava, a tela lê
def guardar(raiz_saida, data: _dt.date, contas, sicoob: dict, inter: dict, log=print,
            caixa: dict | None = None) -> None:
    """Chamado pela Prova depois de ler os bancos. Falha ao gravar só vai ao
    Registro: a Prova continua valendo, o Pagamentos do dia lê de novo."""
    from . import autenticar_inter as ai
    numeros = {ps.digitos(c.numero): c.numero for c in contas
               if c.banco == ps.SICOOB and c.numero and not c.motivo}
    do_sicoob = {d: l for d, l in sicoob.items() if d in numeros}
    # Prova que não leu conta nenhuma do Sicoob (Parar, login que estourou)
    # não grava: um arquivo só de "não lido" desligaria a leitura do Buscar.
    if any(l.saldo is not None for l in do_sicoob.values()):
        try:
            arq = ss.caminho(raiz_saida, data)
            antes = ss.ler(arq, data)[0]
            ss.gravar(juntar_sicoob(antes, do_sicoob, numeros, data), arq)
        except Exception as e:                               # noqa: BLE001
            log(f"[!] não consegui guardar o saldo do Sicoob para o Pagamentos do dia ({e})")
    lidos, nums = inter_para_gravar(contas, inter, data)
    if lidos:
        try:
            ai.gravar_saldos(lidos, ai.caminho_dos_saldos(raiz_saida, data), data, nums)
        except Exception as e:                               # noqa: BLE001
            log(f"[!] não consegui guardar o saldo do Inter para o Pagamentos do dia ({e})")
    lidos, nums = caixa_para_gravar(contas, caixa or {}, data)
    if lidos:
        try:
            ai.gravar_saldos(lidos, caminho_da_caixa(raiz_saida, data), data, nums)
        except Exception as e:                               # noqa: BLE001
            log(f"[!] não consegui guardar o saldo da Caixa para o Pagamentos do dia ({e})")


def tem_banco_lido(raiz_saida, data: _dt.date) -> bool:
    """Algum saldo de banco (Sicoob, Inter ou Caixa) já foi lido em `data`?"""
    from . import autenticar_inter as ai
    sicoob = ss.ler(ss.caminho(raiz_saida, data), data)[0]
    return (any(c.saldo is not None for c in getattr(sicoob, "contas", {}).values())
            or bool(ler_inter(ai.caminho_dos_saldos(raiz_saida, data), data))
            or bool(ler_caixa(caminho_da_caixa(raiz_saida, data), data)))


class BancosDoDia:
    """O Inter e a Caixa dos arquivos do dia na tela do Pagamentos do dia. Os
    arquivos e o cadastro (linha → login/CNPJ) são relidos quando o Buscar
    traz outras contas ou quando um arquivo muda no disco (a Prova gravou
    depois)."""

    def __init__(self, log=print):
        self.log = log
        self._chave_contas = None
        self.contas = []
        self._arquivos = None            # ((caminho, mtime), ...)
        self.lidos = {}

    @staticmethod
    def _marca(arq):
        try:
            return (str(arq), arq.stat().st_mtime_ns)
        except OSError:
            return (str(arq), None)

    def aplicar(self, linhas, contas_erp, mapping, data: _dt.date):
        from conciliacao.frame import RAIZ_SAIDA

        from . import autenticar_inter as ai
        if data != _dt.date.today():
            # Saldo do banco é o de AGORA: com o ATÉ noutro dia, o arquivo
            # daquele dia não entra (revisão de dinheiro, 30/11/2026).
            return list(linhas)
        chave = self._chave_contas
        arqs = ((ps.INTER, ai.caminho_dos_saldos(RAIZ_SAIDA, data)),
                (ps.CAIXA, caminho_da_caixa(RAIZ_SAIDA, data)))
        marcas = tuple(self._marca(a) for _b, a in arqs)
        # O cadastro (login/CNPJ → empresa) é relido também quando um arquivo
        # muda: um login trocado de empresa no meio do dia não leva o saldo junto.
        if (chave is None or chave[0] is not contas_erp or chave[1] is not mapping
                or marcas != self._arquivos):
            self._chave_contas = (contas_erp, mapping)
            try:
                from baixar_comprovantes import contas_inter
                from pagamentos_dia import pagamentos_frame
                mapa_mc, empresas = pagamentos_frame._carregar_mapas()
                self.contas = [c for c in ps.contas_da_prova(
                    linhas, contas_erp, mapping, mapa_mc, empresas, contas_inter.carregar())
                    if c.banco in (ps.INTER, ps.CAIXA)]
            except Exception as e:                           # noqa: BLE001
                self.contas = []
                self.log(f"[!] Inter/Caixa: não consegui ler o cadastro de contas ({e}); "
                         "o saldo do banco fica digitado.")
        if marcas != self._arquivos:
            self._arquivos = marcas
            self.lidos = {}
            for (banco, arq), (_c, mtime) in zip(arqs, marcas, strict=True):
                if mtime is not None:
                    self.lidos.update({(banco, k): v for k, v in ler_inter(arq, data).items()})
        return aplicar_lidos(linhas, self.contas, self.lidos)
