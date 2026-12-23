# -*- coding: utf-8 -*-
"""HTML dos pagamentos das contas PF e Moura Dantas (aba "Pagamentos do dia" › PF).

Pedido do dono (12/11/2026): o que até ali saía de scripts fora do app — ler as
contas de pessoa física e da Moura Dantas que ele escolhe, montar um HTML com
código de barras e QR Pix COM a descrição dentro, marcar "já paguei" com a
conta que pagou e baixar a lista para a baixa no ERP — passa a ser uma aba.

**Quem decide o que entra é a apuração de sempre.** A leitura é a do Buscar
(`leitura_do_dia.ler_pagamentos`, só com `conta_entra` trocado pelas contas
marcadas), então sem anexo, R$ 1,00, `so_com_reembolso`, boleto em imagem e o
resto valem igual às PJ. Este módulo só (1) tira o que o dono mandou tirar
direto — `regras_pf.json`, ao lado do exe, porque são nomes de gente e de obra
e o repositório é público —, (2) separa os reembolsos dos sócios (a caixa da
tela, como nas PJ) e (3) desenha.

**O QR Pix montado pela chave leva a descrição** no sub-campo 02 do campo 26
do BR Code, pela MESMA regra do HTML das PJ (`html_pagamentos.
descricao_para_colar`). O campo 26 tem no máximo 99 caracteres; o que sobra da
chave é o limite. Provado no PagBank em 12/11/2026: o comprovante traz a
"Descrição". QR que veio pronto do fornecedor não muda (o CRC é dele).

Puro: sem tela, sem ERP, sem rede. Os códigos são SVG do `zxingcpp` (já no exe
desde o `qr_pix`).
"""
from __future__ import annotations

import html
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import html_pagamentos, modelos_html, nivel, ocr_boleto, qr_pix
from . import regras_pagamento as regras

ARQ_REGRAS_PF = "regras_pf.json"
#: Link do lançamento no ERP: o MESMO do HTML das PJ, nunca uma cópia.
URL_LANCAMENTO = html_pagamentos.URL_LANCAMENTO


# ---------------------------------------------------------------- contas
def _n(t) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(t or ""))
                   if not unicodedata.combining(c)).upper()


def _chave(t) -> str:
    """Para comparar nomes: sem acento, sem sinal, um espaço só."""
    return re.sub(r"[^A-Z0-9]+", " ", _n(t)).strip()


def e_conta_da_aba(nome) -> bool:
    """A conta aparece na aba PF? Toda conta PESSOA FISICA e toda MOURA DANTAS
    (dono, 12/11/2026: "trazer todas pf + as moura dantas")."""
    u = f" {_chave(nome)} "
    return " PESSOA FISICA " in u or " MOURA DANTAS " in u


#: Bancos das contas de pessoas que pagam as PF pelo celular: vão no alto do
#: seletor do "já paguei". Só ORDENA — qualquer conta pode ser escolhida.
BANCOS_DE_PESSOA = ("PAGBANK", "NEON", "NEXT", "NUBANK", "PICPAY", "MERCADO PAGO",
                    "CONTA PESSOAL")


def e_conta_de_pessoa(nome) -> bool:
    u = f" {_chave(nome)} "
    return (not e_conta_da_aba(nome)
            and any(f" {_chave(b)} " in u for b in BANCOS_DE_PESSOA))


def contas_da_aba(nomes) -> list[str]:
    """As contas da aba, sem repetir, em ordem alfabética."""
    vistos = {}
    for nome in nomes or ():
        nome = str(nome or "").strip()
        if nome and e_conta_da_aba(nome):
            vistos.setdefault(_chave(nome), nome)
    return sorted(vistos.values(), key=_chave)


# ---------------------------------------------------------------- regras do dono
@dataclass
class RegrasPF:
    """O que sai direto, sem perguntar. `cc_fora`: pedaço do centro de custo
    (pós-obra, chácara); `favorecidos_fora`: pedaço do nome de quem recebe."""
    cc_fora: list = field(default_factory=list)
    favorecidos_fora: list = field(default_factory=list)


def carregar_regras(base: Path | None = None) -> RegrasPF:
    """`regras_pf.json` ao lado do exe; ausente ou ilegível = nenhuma regra (o
    app roda igual, só sem as exclusões — a tela avisa)."""
    dados = regras._ler_json(ARQ_REGRAS_PF, base)
    if not isinstance(dados, dict):
        return RegrasPF()
    lista = lambda k: [str(x) for x in (dados.get(k) or []) if str(x).strip()]  # noqa: E731
    return RegrasPF(cc_fora=lista("cc_fora"), favorecidos_fora=lista("favorecidos_fora"))


def _contem(texto, pedacos) -> str:
    """O pedaço (como escrito na regra) que aparece em `texto`, ou ""."""
    alvo = f" {_chave(texto)} "
    for p in pedacos:
        k = _chave(p)
        if k and f" {k} " in alvo:
            return p
    return ""


def _e_cartao_ou_link(r: dict) -> bool:
    return bool(re.search(r"CART[AÃ]O|LINK", _n(r.get("tipo"))))


@dataclass
class Separacao:
    entram: list            # [(conta, registro)]
    fora: list              # [(conta, registro, motivo)]
    reembolsos: list        # [(conta, registro, pessoa)] — dos sócios, com a caixa desligada


def separar(resultado, regras_pf: RegrasPF, pessoas=(), reembolso_ligado=True) -> Separacao:
    """O que entra, o que sai direto (com o motivo) e os reembolsos dos sócios.

    Os omitidos da apuração (`resultado.omitidos`) vão para `fora` com o
    motivo deles — nada some calado. Reembolso dos `pessoas` (o mesmo
    `e_reembolso_de` da caixa das PJ) com a caixa desligada vai para
    `reembolsos`, que o HTML mostra recolhidos e deixa pôr de volta."""
    sep = Separacao([], [], [])
    pessoas = [p for p in (pessoas or ()) if str(p).strip()]
    for conta, regs in (getattr(resultado, "contas", None) or {}).items():
        for r in regs:
            cc = _contem(r.get("centro_custo"), regras_pf.cc_fora)
            quem = _contem(r.get("favorecido"), regras_pf.favorecidos_fora)
            if cc:
                sep.fora.append((conta, r, f"centro de custo {cc} (sai direto)"))
            elif quem:
                sep.fora.append((conta, r, f"{quem} (sai direto)"))
            elif _e_cartao_ou_link(r):
                sep.fora.append((conta, r, "pagamento por cartão ou link"))
            elif (not reembolso_ligado and pessoas
                  and html_pagamentos.e_reembolso_de(r.get("reembolso_para"), pessoas)):
                sep.reembolsos.append((conta, r, r.get("reembolso_para")))
            else:
                sep.entram.append((conta, r))
    for o in getattr(resultado, "omitidos", None) or ():
        sep.fora.append((o.get("conta") or "", {
            "favorecido": o.get("favorecido"), "valor": o.get("valor"),
            "vencimento": o.get("vencimento") or "", "id": o.get("id") or ""},
            o.get("motivo") or "não entrou"))
    return sep


# ---------------------------------------------------------------- Pix estático
def _tlv(i: str, v: str) -> str:
    return f"{i}{len(v):02d}{v}"


def _cpf_valido(d: str) -> bool:
    if len(d) != 11 or d == d[0] * 11:
        return False
    for k in (9, 10):
        s = sum(int(d[i]) * (k + 1 - i) for i in range(k))
        if (s * 10 % 11) % 10 != int(d[k]):
            return False
    return True


def chave_normalizada(chave, original: str = "") -> tuple[str, str]:
    """(chave como o DICT a guarda, tipo) ou ("", motivo).

    O TIPO não se chuta (revisão de dinheiro, 13/11/2026): vem de
    `regras.tipo_de_chave_pix` — o tipo declarado no texto ORIGINAL do
    lançamento ("PIX CPF: …"), senão o formato inequívoco; onze dígitos só
    viram CPF com o DV fechando e sem cara de celular, e celular só com DDD
    da lista e sem fechar o CPF. Ambíguo, CPF/CNPJ que não fecha no DV ou
    tipo desconhecido = sem QR, com o motivo."""
    c = str(chave or "").strip()
    if not c:
        return "", "sem chave Pix"
    d = re.sub(r"\D", "", c)
    tipo = ""
    if original and d and d in re.sub(r"\D", "", original):
        tipo = regras.tipo_de_chave_pix(original)
    tipo = tipo or regras.tipo_de_chave_pix(c)
    if tipo == regras.CHAVE_EMAIL and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", c):
        return c.lower(), "e-mail"
    if tipo == regras.CHAVE_ALEATORIA:
        m = re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", c)
        if m:
            return m.group(0).lower(), "aleatória"
    if tipo == regras.CHAVE_CPF and len(d) == 11 and _cpf_valido(d):
        return d, "CPF"
    if tipo == regras.CHAVE_CNPJ and len(d) == 14 and regras.documento_valido(d):
        return d, "CNPJ"
    if tipo == regras.CHAVE_TELEFONE:
        if len(d) == 13 and d.startswith("55"):
            d = d[2:]
        if len(d) in (10, 11):
            return "+55" + d, "celular"
    if tipo in (regras.CHAVE_CPF, regras.CHAVE_CNPJ):
        return "", f"chave {tipo} que não fecha no dígito verificador ({c})"
    return "", f"chave Pix de tipo incerto ({c}): confira de quem é e pague à mão"


def limite_da_descricao(chave: str) -> int:
    """Quanto cabe no sub-campo 02: o campo 26 tem 99, o GUI 18 com o TLV, a
    chave o tamanho dela + 4, o 02 mais 4. Nunca mais de 72."""
    return max(0, min(99 - 18 - 4 - len(chave) - 4, 72))


def descricao_do_pix(registro: dict, chave: str) -> str:
    """A descrição do HTML das PJ, sem acento nem sinal (o banco recusa)."""
    lim = limite_da_descricao(chave)
    if not lim:
        return ""
    d = html_pagamentos.descricao_para_colar(registro, None, limite=lim)
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", "", _n(d))).strip()[:lim]


def pix_estatico(chave: str, valor: float, nome: str, descricao: str = "") -> str:
    nome = re.sub(r"[^A-Z0-9 ]", "", _n(nome))[:25].strip() or "RECEBEDOR"
    mai = (_tlv("00", "br.gov.bcb.pix") + _tlv("01", chave)
           + (_tlv("02", descricao) if descricao else ""))
    corpo = (_tlv("00", "01") + _tlv("26", mai) + _tlv("52", "0000") + _tlv("53", "986")
             + _tlv("54", f"{valor:.2f}") + _tlv("58", "BR") + _tlv("59", nome)
             + _tlv("60", "GOIANIA") + _tlv("62", _tlv("05", "***")) + "6304")
    return corpo + qr_pix.crc16(corpo)


# ---------------------------------------------------------------- itens
@dataclass
class Item:
    conta: str
    registro: dict
    grupo: str                       # "BOLETO" ou "PIX"
    codigos: list                    # [(rótulo, conteúdo, "barras"|"qr", texto mostrado)]
    alertas: list
    notas: list
    titulo_id: str = ""
    reembolso_de: str = ""           # pessoa, quando veio da caixa de reembolso
    escondido: bool = False          # ATENÇÃO: código atrás de "conferi — mostrar"


def _copia_e_cola(dados) -> bool:
    return bool(dados) and str(dados).startswith("000201") and qr_pix.valido(str(dados))


MOTIVO_A_MAO = "a observação manda pagar outra pessoa — pague à mão"


def copia_e_cola_da_observacao(r: dict) -> tuple[str, str]:
    """(código, "") quando a observação do lançamento traz o Pix copia-e-cola
    DESTE lançamento; ("", por quê) quando traz e não serve; ("", "") sem código.

    Pedido do dono de 27/11/2026 ("transformar esse código em QR code"): a
    guia do cartório vem com o copia-e-cola escrito na observação, e a linha
    saía "pague à mão" sem nada para escanear. O código vem SÓ de
    `registro["pix_da_observacao"]`, que o `relatorio` preenche quando a
    observação não manda pagar mais ninguém — nunca do QR de um anexo. Aqui se
    confere o valor embutido (igual ao do lançamento, ou sem valor) e o nome do
    campo 59 (`relatorio.recebedor_confere`)."""
    from . import relatorio
    br = str(r.get("pix_da_observacao") or "").strip()
    if not _copia_e_cola(br):
        return "", ""
    nome, v = qr_pix.recebedor(br), qr_pix.valor(br)
    if v is not None and abs(v - float(r.get("valor") or 0)) >= 0.005:
        return "", f"o código da observação é de R$ {_brl(v)}, não do valor do lançamento"
    if not relatorio.recebedor_confere(nome, r.get("favorecido")):
        return "", f"o código da observação paga {nome or '?'}, não {r.get('favorecido')}"
    return br, ""


def bloqueio_duro(r: dict) -> str:
    """O que nunca se paga pelo código da linha: o código é de outro valor ou
    de outro momento, ou o dinheiro vai para outra pessoa."""
    status = _chave(r.get("status"))
    motivos = []
    if status.startswith("JA PAGO"):
        motivos.append("já pago — não pagar de novo")
    if r.get("parcial") or "PARCIAL" in status:
        motivos.append("pagamento parcial: o código é do valor cheio")
    if r.get("valor_diverge") or "DIVERGE" in status:
        motivos.append("o valor do documento diverge do lançamento")
    if "ALTERADO" in status:
        motivos.append("o lançamento mudou durante a leitura — gere de novo")
    if "PAGAR A MAO" in _chave(r.get("obs")):
        motivos.append(MOTIVO_A_MAO)
    return "; ".join(motivos)


def item_do_registro(conta: str, r: dict, titulo_id: str = "", original: str = "") -> Item:
    """Os códigos de UMA linha: boleto → código de barras (+ o QR do mesmo
    boleto); Pix → o copia-e-cola que veio pronto, ou o QR montado pela chave
    com a descrição dentro. Sem nada para escanear, alerta — nunca chute."""
    tipo, dados = str(r.get("tipo") or ""), str(r.get("dados") or "")
    valor = float(r.get("valor") or 0)
    codigos, alertas, notas = [], [], []
    # Revisão de dinheiro (13/11/2026). Dois níveis:
    # - o que NÃO se paga pelo código (parcial, valor que diverge, alterado na
    #   leitura, pagar à mão, já pago): nenhum código, só o motivo;
    # - o resto das ATENÇÕES (a mesma régua do Copiar das PJ): o código fica
    #   ESCONDIDO atrás de "conferi — mostrar o código".
    duro = bloqueio_duro(r)
    conferir_obs = ""
    if duro == MOTIVO_A_MAO and str(tipo).upper() == "PIX":
        # O único bloqueio é o "pague à mão" e a observação é o copia-e-cola
        # deste lançamento: vira QR, escondido atrás do "conferi".
        br, porque = copia_e_cola_da_observacao(r)
        if br:
            avisos = ["CONFIRA ANTES DE PAGAR: o código Pix veio da observação do "
                      "lançamento — confira o nome e o valor que o banco mostra"]
            if qr_pix.valor(br) is None:
                avisos.append(f"o código não traz o valor: pague R$ {_brl(valor)}")
            return Item(conta=conta, registro=r, grupo="PIX",
                        codigos=[("QR Pix da observação do lançamento", br, "qr", br)],
                        alertas=avisos, notas=[], titulo_id=titulo_id, escondido=True)
        if porque:
            duro = f"{duro} ({porque})"
        elif r.get("pix_pela_observacao") and dados and not _copia_e_cola(dados):
            # A observação MANDA pagar esta chave (dono, 11/12/2026: "essa
            # informação tem que sobrepor a forma de pagar do cadastro"). O QR
            # sai pela chave dela, escondido atrás do "conferi", nunca solto.
            duro = ""
            conferir_obs = ("a chave Pix veio da OBSERVAÇÃO do lançamento, não do "
                            "cadastro — confira o nome que o banco mostra"
                            + (f" ({r.get('nome_da_observacao')})"
                               if r.get("nome_da_observacao") else ""))
    if duro:
        return Item(conta=conta, registro=r,
                    grupo="BOLETO" if tipo.upper().startswith("BOLETO") else "PIX",
                    codigos=[], alertas=[f"NÃO PAGAR POR AQUI: {duro}"],
                    notas=[], titulo_id=titulo_id)
    conferir = html_pagamentos._motivo_do_bloqueio(r)
    if conferir_obs:
        conferir = "; ".join(filter(None, [conferir_obs, conferir]))
    if conferir:
        alertas.append(f"CONFIRA ANTES DE PAGAR: {conferir}")
    if tipo.upper().startswith("BOLETO"):
        grupo = "BOLETO"
        barras = ocr_boleto.codigo_de_barras(dados) if dados else ""
        if barras:
            codigos.append(("Código de barras", barras, "barras", ocr_boleto.formatar(dados)))
        if _copia_e_cola(r.get("pix_qr")):
            codigos.append(("QR Pix do boleto", r["pix_qr"], "qr", r["pix_qr"]))
    else:
        grupo = "PIX"
        if _copia_e_cola(dados):
            codigos.append(("QR Pix (veio pronto)", dados, "qr", dados))
        elif dados:
            chave, tipo_ch = chave_normalizada(dados, original)
            if chave:
                nome = ((r.get("reembolso_nome") if r.get("reembolso") else "")
                        or (r.get("nome_da_observacao") if r.get("pix_pela_observacao") else "")
                        or r.get("favorecido"))
                desc = descricao_do_pix(r, chave)
                br = pix_estatico(chave, valor, nome or "", desc)
                codigos.append((f"QR Pix montado pela chave ({tipo_ch})", br, "qr", chave))
                if desc:
                    notas.append(f"descrição no QR: {desc}")
                if r.get("reembolso"):
                    notas.append(f"reembolso: o dinheiro vai para {nome}, não para "
                                 f"{r.get('favorecido')}")
            else:
                alertas.append(tipo_ch)
    if not codigos:
        alertas.append("nada para escanear — abrir o anexo")
    return Item(conta=conta, registro=r, grupo=grupo, codigos=codigos,
                alertas=list(dict.fromkeys(alertas)), notas=notas, titulo_id=titulo_id,
                escondido=bool(conferir))


def itens(entram, titulos=None, originais=None) -> list[Item]:
    """Boletos primeiro, do maior para o menor; depois Pix. O mesmo código em
    dois lançamentos (fora a chave, que se repete com o fornecedor) vira
    alerta nos dois: é pagar em dobro. `originais` = {id: paidToBankAccount},
    de onde sai o tipo DECLARADO da chave."""
    titulos, originais = titulos or {}, originais or {}
    saida = [item_do_registro(c, r, titulos.get(str(r.get("id")), ""),
                              originais.get(str(r.get("id")), "")) for c, r in entram]
    _acusar_repetidos(saida)
    return saida


def _ordem(i: "Item"):
    return (0 if i.grupo == "BOLETO" else 1, -float(i.registro.get("valor") or 0),
            i.registro.get("vencimento") or "")


def _acusar_repetidos(saida) -> None:
    saida.sort(key=_ordem)
    por_codigo = {}
    for it in saida:
        for rot, conteudo, cl, _t in it.codigos:
            if "chave" in rot:
                continue
            por_codigo.setdefault(re.sub(r"\D", "", conteudo) if cl == "barras" else conteudo,
                                  set()).add(id(it))
    # A chave que a OBSERVAÇÃO manda pagar (dono, 11/12/2026) com o mesmo
    # valor em dois lançamentos é o título lançado duas vezes: o boleto que
    # acusaria a repetição não é mais lido (revisão de dinheiro, 11/12/2026).
    for it in saida:
        if it.registro.get("pix_pela_observacao"):
            k = ("obs", re.sub(r"\W", "", str(it.registro.get("dados") or "")).lower(),
                 round(float(it.registro.get("valor") or 0), 2))
            por_codigo.setdefault(k, set()).add(id(it))
    for it in saida:
        if it.registro.get("pix_pela_observacao"):
            k = ("obs", re.sub(r"\W", "", str(it.registro.get("dados") or "")).lower(),
                 round(float(it.registro.get("valor") or 0), 2))
            if len(por_codigo.get(k, ())) > 1:
                it.alertas.append(f"MESMA CHAVE E VALOR em {len(por_codigo[k])} "
                                  "lançamentos — risco de pagar em dobro")
                continue
        for rot, conteudo, cl, _t in it.codigos:
            if "chave" in rot:
                continue
            k = re.sub(r"\D", "", conteudo) if cl == "barras" else conteudo
            if len(por_codigo.get(k, ())) > 1:
                it.alertas.append(f"MESMO CÓDIGO em {len(por_codigo[k])} lançamentos — "
                                  "risco de pagar em dobro")
                break


# ---------------------------------------------------------------- desenho
def _svg(texto: str, cl: str) -> str:
    import zxingcpp
    fmt = zxingcpp.BarcodeFormat.ITF if cl == "barras" else zxingcpp.BarcodeFormat.QRCode
    s = zxingcpp.write_barcode_to_svg(zxingcpp.create_barcode(texto, fmt))
    s = s[s.find("<svg"):]
    m = re.match(r'<svg width="(\d+(?:\.\d+)?)" height="(\d+(?:\.\d+)?)"', s)
    if m:
        ajuste = "none" if cl == "barras" else "xMidYMid meet"
        s = s.replace(m.group(0), f'<svg viewBox="0 0 {m.group(1)} {m.group(2)}" '
                                  f'preserveAspectRatio="{ajuste}" shape-rendering="crispEdges"', 1)
    return s


def _e(t) -> str:
    return html.escape(str(t if t is not None else ""))


def _brl(v) -> str:
    return f"{float(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _data(iso) -> str:
    try:
        return date.fromisoformat(str(iso)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return "—"


def chave_da_marca(r: dict) -> str:
    """A marca do "já paguei" é por LINHA: o lançamento dividido em N boletos
    tem N linhas com o mesmo id (`boletos_somados`), e marcar uma não pode
    marcar as outras (revisão de dinheiro, 13/11/2026). A forma do HTML das
    PJ: "<id>#<dígitos da linha>"."""
    ident = str(r.get("id") or "")
    if r.get("parte") and r.get("parte_linha"):
        return f"{ident}#{r.get('parte_linha')}"
    return ident


def _etiqueta_ia(r: dict) -> str:
    """A etiqueta "lido por IA" (tipo de papel, total lido e provas) do cartão;
    vazia quando nenhum anexo da linha foi para a IA."""
    e = nivel.etiqueta_da_ia(r)
    if not e:
        return ""
    itens = "".join(f"<li>{_e(x)}</li>" for x in e["linhas"])
    return (f'<div class="ia-tag"><b>{_e(e["titulo"])}</b>'
            f'{f"<ul>{itens}</ul>" if itens else ""}</div>')


def _cartao(k: int, it: Item, hoje: date, recolhido: bool = False, ordem: int = 0) -> str:
    r = it.registro
    venc = str(r.get("vencimento") or "")[:10]
    vencido = bool(venc) and venc < hoje.isoformat()
    # O nível da linha (spec de 19/11/2026): só mostra; o que esconde ou tira
    # o código continua sendo `bloqueio_duro` e `escondido`.
    nv = nivel.nivel_da_linha(r, bloqueio="; ".join(it.alertas), vencido=vencido)
    parcela = r.get("parcela") or {}
    texto_parcela = (f"Parcela {parcela.get('numero') or '?'} de {parcela.get('total')}"
                     if int(parcela.get("total") or 0) > 1 else "")
    blocos = "".join(
        f'<figure class="cod {cl}"><figcaption>{_e(rot)}</figcaption>{_svg(conteudo, cl)}'
        f'<div class="txt"><code>{_e(t)}</code><button type="button" data-copiar="{_e(t)}">'
        f'Copiar</button></div></figure>'
        for rot, conteudo, cl, t in it.codigos)
    if blocos and it.escondido:
        blocos = (f'<details class="conferir"><summary>Conferi o alerta — mostrar o código'
                  f'</summary>{blocos}</details>')
    lista = lambda xs, cl: (f'<ul class="{cl}">' + "".join(f"<li>{_e(x)}</li>" for x in xs)  # noqa: E731
                            + "</ul>") if xs else ""
    desc = html_pagamentos.descricao_para_colar(r, it.conta)
    quem = (f"{r.get('reembolso_nome')} (reembolso de {r.get('favorecido')})"
            if r.get("reembolso") and r.get("reembolso_nome") else r.get("favorecido"))
    return f'''
<article class="card{' atencao' if it.alertas else ''}{' reemb' if recolhido else ''}" data-id="{_e(chave_da_marca(r))}" data-lanc="{_e(r.get('id'))}" data-parte="{_e(r.get('parte') or '')}" data-tpid="{_e(it.titulo_id)}" data-forn="{_e(r.get('favorecido'))}" data-venc="{_e(venc)}" data-centavos="{round(float(r.get('valor') or 0) * 100)}" data-ordem="{ordem or k}" data-grupo="{_e(it.grupo)}" data-conta="{_e(it.conta)}" data-atencao="{1 if it.alertas else 0}">
  <header>
    <span class="num">{k}</span>
    <span class="grupo g-{it.grupo.lower()}">{it.grupo}</span>
    <span class="valor">R$ {_brl(r.get('valor'))}</span>
    <span class="venc{' vencido' if vencido else ''}">venc. {_data(venc)}</span>
    <span class="status s-{nv.nome} s-{'at' if it.alertas else 'ok'}">{_e(nivel.rotulo(nv))}</span>
    {f'<span class="tagre">reembolso para {_e(it.reembolso_de)}</span>' if recolhido else ''}
    <label class="pago"><input type="checkbox" class="chk"> já paguei</label>
    <span class="pela"></span>
    <button type="button" class="excl" title="Tira esta linha da lista e dos totais. Não exclui no Mais Controle.">Excluir da lista</button>
  </header>
  <div class="corpo">
    <div class="codigos">{blocos or '<p class="semcod">sem código para escanear</p>'}</div>
    <div class="info">
      <h3>{_e(quem)}</h3>
      {f'<p class="parcela">{_e(texto_parcela)}</p>' if texto_parcela else ''}
      {f'<p class="obs-parcela">Observação: {_e(r.get("obs_parcela"))}</p>' if r.get("obs_parcela") else ''}
      {_etiqueta_ia(r)}
      {lista([m for m in nv.motivos if m != '; '.join(it.alertas)], 'motivos')}
      <dl>
        <dt>Conta</dt><dd>{_e(it.conta)}</dd>
        <dt>Obra / CC</dt><dd>{_e(r.get('centro_custo') or '—')}</dd>
        <dt>OC</dt><dd>{_e(r.get('oc') or '—')}</dd>
        <dt>Para colar</dt><dd><code>{_e(desc)}</code> <button type="button" data-copiar="{_e(desc)}">Copiar</button></dd>
      </dl>
      {lista(it.alertas, 'alertas')}{lista(it.notas, 'notas')}
      {lista([str(x) for x in (r.get('conferencia') or []) if str(x).strip()] if isinstance(r.get('conferencia'), list) else ([r.get('conferencia')] if r.get('conferencia') else []), 'confs')}
      {lista([str(x) for x in (r.get('obs') or []) if str(x).strip()] if isinstance(r.get('obs'), list) else ([r.get('obs')] if r.get('obs') else []), 'obs')}
      <a class="link" href="{URL_LANCAMENTO}{_e(r.get('id'))}" target="_blank" rel="noopener">Abrir no Mais Controle</a>
    </div>
  </div>
</article>'''


def pagina(itens_, fora, reembolsos, contas_pagadoras, ini: date, fim: date,
           nome_arquivo: str, contas_lidas=(), hoje: date | None = None, *,
           reembolsos_na_lista: bool = False, pessoas=()) -> str:
    """O HTML inteiro. `reembolsos` = [Item] dos sócios: vão SEMPRE no HTML, e
    o botão do topo os põe na lista ou na seção recolhida sem gerar de novo
    (dono, 24/11/2026: "pra não precisar gerar 2 HTML"). `reembolsos_na_lista`
    é só como a página abre. Recolhido, cada um tem o mesmo "já paguei".
    `contas_pagadoras` = [{"id", "nome", "saldo"}] para o "já paguei"."""
    hoje = hoje or date.today()
    # Uma ordem só para as duas listas: o reembolso posto de volta entra no
    # lugar em que estaria se tivesse vindo junto (boleto antes de Pix, valor).
    posicao = {id(it): n for n, it in enumerate(sorted(list(itens_) + list(reembolsos),
                                                       key=_ordem), 1)}
    na_lista = sorted(list(itens_) + (list(reembolsos) if reembolsos_na_lista else []),
                      key=_ordem)
    recolhidos = [] if reembolsos_na_lista else list(reembolsos)
    sao_re = {id(it) for it in reembolsos}
    cards = "".join(_cartao(k, it, hoje, recolhido=id(it) in sao_re, ordem=posicao[id(it)])
                    for k, it in enumerate(na_lista, 1))
    cards_re = "".join(_cartao(k, it, hoje, recolhido=True, ordem=posicao[id(it)])
                       for k, it in enumerate(recolhidos, len(na_lista) + 1))
    itens_ = na_lista
    nomes = " e ".join(str(p) for p in pessoas if str(p).strip()) or "dos sócios"
    tot = lambda xs: sum(float(i.registro.get("valor") or 0) for i in xs)  # noqa: E731
    botao_re = (f'<label class="togre"><input type="checkbox" id="togRe"'
                f'{" checked" if reembolsos_na_lista else ""}> Reembolsos para {_e(nomes)} '
                f'na lista ({len(reembolsos)} · R$ {_brl(tot(reembolsos))})</label>'
                if reembolsos else "")
    bol = [i for i in itens_ if i.grupo == "BOLETO"]
    pix = [i for i in itens_ if i.grupo == "PIX"]
    por_conta = {}
    for i in itens_:
        por_conta.setdefault(i.conta, []).append(i)
    resumo_contas = "".join(f"<li>{_e(c)}: {len(v)} · R$ {_brl(tot(v))}</li>"
                            for c, v in sorted(por_conta.items()))
    fora_html = "".join(
        f"<li>{_e(r.get('favorecido') or '?')} — R$ {_brl(r.get('valor'))} — "
        f"venc. {_data(r.get('vencimento'))} — {_e(conta)} — {_e(m)}</li>"
        for conta, r, m in sorted(fora, key=lambda x: (str(x[2]), -float(x[1].get('valor') or 0))))
    pf = [c for c in contas_pagadoras if e_conta_de_pessoa(c.get("nome"))]
    # Uma chave só para todos os HTMLs das PF (revisão de dinheiro,
    # 13/11/2026): o pago num HTML aparece pago no do dia seguinte, enquanto a
    # baixa no ERP não acontece — períodos que se cruzam não perdem a marca.
    chave = "pagamentos_pf"
    return (MODELO
            .replace("__PERIODO__", f"{ini:%d/%m} a {fim:%d/%m/%Y}")
            .replace("__CONTAS_LIDAS__", _e(", ".join(contas_lidas) or "—"))
            .replace("__NB__", str(len(bol))).replace("__TB__", _brl(tot(bol)))
            .replace("__NP__", str(len(pix))).replace("__TP__", _brl(tot(pix)))
            .replace("__NT__", str(len(itens_))).replace("__TT__", _brl(tot(itens_)))
            .replace("__NA__", str(sum(1 for i in itens_ if i.alertas)))
            .replace("__POR_CONTA__", resumo_contas)
            .replace("__CARDS__", cards)
            .replace("__BOTAO_RE__", botao_re)
            .replace("__ESCONDE_RE__", " hidden" if not recolhidos else "")
            .replace("__NR__", str(len(reembolsos))).replace("__TR__", _brl(tot(reembolsos)))
            .replace("__CARDS_RE__", cards_re)
            .replace("__NF__", str(len(fora))).replace("__FORA__", fora_html)
            .replace("__STORAGE__", json.dumps(chave))
            .replace("__CONTAS__", json.dumps(
                [{"id": c.get("id"), "nome": c.get("nome"), "saldo": c.get("saldo"),
                  "pf": c in pf} for c in contas_pagadoras], ensure_ascii=False))
            .replace("__GERADO__", json.dumps(datetime.now().isoformat(timespec="microseconds")))
            .replace("__ARQUIVO__", json.dumps(nome_arquivo)))


#: A conta do lançamento não veio na lista de contas do ERP (o usuário do app
#: pode estar bloqueado nela) e entrou sem ser marcada (dono, 17/12/2026).
ALERTA_FORA_DA_LISTA = ("CONTA FORA DA LISTA: a conta deste lançamento não aparece na "
                        "lista de contas do ERP para este usuário (bloqueado nela?) — "
                        "confira de que conta pagar e se o título não foi relançado em "
                        "outra conta; dê a baixa desta linha à mão no ERP, na conta certa")


#: Conta da aba que o ERP esconde deste usuário e que o dono pôs na lista
#: (`pf_na_tela.adotar_bloqueadas`, 18/12/2026): entra como as outras, mas a
#: baixa é à mão — a conta não está no seletor do «Já paguei».
ALERTA_CONTA_BLOQUEADA = ("CONTA BLOQUEADA NO ERP: este usuário não vê esta conta na lista "
                          "de contas — dê a baixa desta linha à mão no ERP, na conta certa")


def nome_do_arquivo(ini: date, fim: date) -> str:
    return f"pagamentos_pf_{ini.isoformat()}_a_{fim.isoformat()}.html"


@dataclass
class Gerado:
    caminho: Path
    entram: int
    total: float
    fora: int
    reembolsos: int


def gravar(resultado, lancamentos, pasta: Path, ini: date, fim: date, *, regras_pf: RegrasPF,
           pessoas=(), reembolso_ligado=True, contas_pagadoras=(), contas_lidas=(),
           hoje: date | None = None, contas_fora_da_lista=(),
           contas_bloqueadas=()) -> Gerado:
    """Separa, desenha e grava `pagamentos_pf_<ini>_a_<fim>.html` em `pasta`.

    Os reembolsos dos `pessoas` vão SEMPRE no HTML, marcados; `reembolso_ligado`
    só diz se a página abre com eles na lista (o botão do topo troca).
    `contas_fora_da_lista` (`LeituraDosPagamentos.contas_fora_da_lista`): as
    linhas delas levam o alerta `ALERTA_FORA_DA_LISTA` e a conta aparece em
    "Contas lidas" com "(fora da lista)" — entrou sem o dono marcar."""
    sep = separar(resultado, regras_pf, pessoas, reembolso_ligado=False)
    titulos = {str(i.get("id")): str(i.get("tradePayableId") or "") for i in lancamentos or ()}
    originais = {str(i.get("id")): str(i.get("paidToBankAccount") or "")
                 for i in lancamentos or ()}
    lista = itens(sep.entram, titulos, originais)
    recolhidos = itens([(c, r) for c, r, _p in sep.reembolsos], titulos, originais)
    # O mesmo código numa linha comum e num reembolso recolhido também é dobro.
    todos = lista + recolhidos
    for it in todos:
        it.alertas = [a for a in it.alertas if not a.startswith("MESMO CÓDIGO")]
    fora_da_lista = {_chave(c) for c in contas_fora_da_lista or ()}
    for it in todos:
        if _chave(it.conta) in fora_da_lista:
            it.alertas.append(ALERTA_FORA_DA_LISTA)
    bloqueadas = {_chave(c) for c in contas_bloqueadas or ()} - fora_da_lista
    for it in todos:
        if _chave(it.conta) in bloqueadas:
            it.alertas.append(ALERTA_CONTA_BLOQUEADA)
    contas_lidas = list(contas_lidas) + [f"{c} (fora da lista)"
                                         for c in contas_fora_da_lista or ()]
    _acusar_repetidos(todos)
    lista.sort(key=_ordem)
    recolhidos.sort(key=_ordem)
    pessoa_de = {id(r): str(p or "") for _c, r, p in sep.reembolsos}
    for it in recolhidos:
        it.reembolso_de = pessoa_de.get(id(it.registro), "")
    nome = nome_do_arquivo(ini, fim)
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / nome
    caminho.write_text(pagina(lista, sep.fora, recolhidos, list(contas_pagadoras), ini, fim,
                              nome, contas_lidas, hoje, reembolsos_na_lista=reembolso_ligado,
                              pessoas=pessoas), encoding="utf-8")
    abertos = lista + (recolhidos if reembolso_ligado else [])
    return Gerado(caminho, len(abertos),
                  sum(float(i.registro.get("valor") or 0) for i in abertos),
                  len(sep.fora), len(recolhidos))


MODELO = modelos_html.com_filtro(r'''<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pagamentos PF e Moura Dantas</title>
<style>
:root { --bg:#f6f7f9; --card:#fff; --tx:#111827; --mu:#6b7280; --bd:#e5e7eb; --ok:#047857; --okbg:#ecfdf5;
  --at:#b45309; --atbg:#fffbeb; --bad:#b91c1c; --badbg:#fef2f2; --ac:#1d4ed8; }
* { box-sizing:border-box }
body { margin:0; background:var(--bg); color:var(--tx); font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif }
.wrap { max-width:1400px; margin:0 auto; padding:20px 16px 60px }
h1 { font-size:22px; margin:0 0 4px } .sub { color:var(--mu); margin:0 0 16px }
.resumo { display:flex; flex-wrap:wrap; gap:10px; margin-bottom:12px; position:sticky; top:0; background:var(--bg); padding:8px 0; z-index:2 }
.resumo div { background:var(--card); border:1px solid var(--bd); border-radius:10px; padding:8px 12px }
.resumo b { display:block; font-size:17px }
.resumo div.filtro { cursor:pointer; user-select:none }
.resumo div.filtro:hover { border-color:var(--ac) }
.resumo div.filtro.ativo { border-color:var(--ac); box-shadow:0 0 0 2px var(--ac) inset; background:#eef2ff }
.resumo div.filtro::after { content:'clique para filtrar'; display:block; font-size:11px; color:var(--mu) }
.resumo div.filtro.ativo::after { content:'filtrando — clique para ver tudo'; color:var(--ac) }
.card.oculto { display:none }
#avisoFiltro { margin:0 0 12px; padding:8px 12px; border-radius:10px; background:#eef2ff; color:var(--ac); font-weight:600 }
button.excl { color:var(--bad); border-color:#fecaca }
#excluidos .card { opacity:.6 }
#excluidos button.excl { color:var(--ok); border-color:#a7f3d0 }
.porconta { margin:0 0 16px; color:var(--mu); font-size:14px }
.card { background:var(--card); border:1px solid var(--bd); border-left:5px solid var(--ok); border-radius:12px; margin:0 0 16px; overflow:hidden }
.card.atencao { border-left-color:var(--at) }
.card.feito { opacity:.45 } .card.feito .codigos { filter:grayscale(1) }
header { display:flex; flex-wrap:wrap; align-items:center; gap:10px; padding:10px 14px; border-bottom:1px solid var(--bd) }
.num { color:var(--mu); font-weight:600 }
.grupo { font-size:12px; font-weight:700; padding:2px 8px; border-radius:99px; background:#eef2ff; color:var(--ac) }
.g-pix { background:#ecfeff; color:#0e7490 }
.valor { font-size:20px; font-weight:700 }
.venc { font-size:13px; padding:2px 8px; border-radius:99px; background:#f3f4f6 } .venc.vencido { background:var(--badbg); color:var(--bad) }
.status, .tagre { font-size:12px; font-weight:700; padding:2px 8px; border-radius:99px }
.s-ok { background:var(--okbg); color:var(--ok) } .s-at { background:var(--atbg); color:var(--at) }
.status.s-PODE_PAGAR { background:var(--okbg); color:var(--ok) } .status.s-OLHE { background:var(--atbg); color:var(--at) }
.status.s-NAO_LI { background:var(--bad); color:#fff }
.parcela { font-weight:700; margin:2px 0 } .obs-parcela { margin:2px 0 }
.motivos { font-size:.92em; padding-left:18px; margin:4px 0 }
.ia-tag { margin:4px 0; border:1px dashed #b45309; border-radius:6px; padding:3px 8px; font-size:.9em }
.ia-tag b { color:#b45309 } .ia-tag ul { margin:2px 0 0; padding-left:18px }
.tagre { background:#f5f3ff; color:#6d28d9 }
.togre { display:inline-flex; gap:8px; align-items:center; background:#f5f3ff; color:#6d28d9; border:1px solid #ddd6fe; border-radius:10px; padding:8px 12px; margin:0 0 12px; font-weight:600; cursor:pointer }
.togre input { width:18px; height:18px }
.pago { margin-left:auto; font-size:14px; cursor:pointer }
.pela { font-size:12px; color:var(--ok); font-weight:600 }
#modal { position:fixed; inset:0; background:rgba(17,24,39,.45); display:none; align-items:center; justify-content:center; z-index:60; padding:16px }
#modal.on { display:flex }
#modal .box { background:#fff; border-radius:12px; padding:18px; width:min(520px,100%); box-shadow:0 10px 30px rgba(0,0,0,.25) }
#modal h2 { font-size:17px; margin:0 0 4px } #modal p { margin:0 0 12px; color:var(--mu); font-size:14px }
#modal label { display:block; font-size:13px; color:var(--mu); margin:10px 0 4px }
#modal select, #modal input { width:100%; font:inherit; padding:8px; border:1px solid var(--bd); border-radius:8px }
#modal .acoes { display:flex; gap:8px; justify-content:flex-end; margin-top:16px }
#modal .acoes button { font-size:14px; padding:7px 14px } #modal .acoes .ok { background:var(--ac); color:#fff; border-color:var(--ac) }
.baixas { display:flex; gap:8px; flex-wrap:wrap; align-items:center } .baixas button { font-size:13px; padding:6px 12px }
.corpo { display:grid; grid-template-columns:minmax(0,680px) minmax(0,1fr); gap:18px; padding:14px }
@media (max-width:760px) { .corpo { grid-template-columns:1fr } .resumo { position:static } }
figure.cod { margin:0 0 14px; background:#fff; padding:10px; border:1px solid var(--bd); border-radius:10px }
figure.cod figcaption { font-size:12px; color:var(--mu); margin-bottom:6px }
figure.cod svg { display:block; width:100%; height:auto; background:#fff }
figure.qr svg { max-width:240px; margin:0 auto; padding:10px; cursor:zoom-in }
figure.barras svg { height:300px; padding:14px 22px; cursor:zoom-in }
figure.cod figcaption::after { content:' · clique no código para tela cheia'; color:var(--ac) }
#zoom { position:fixed; inset:0; background:#fff; z-index:50; display:none; align-items:center; justify-content:center; flex-direction:column; cursor:zoom-out; padding:2vh 2vw }
#zoom.on { display:flex }
#zoom svg { width:auto; height:auto; max-width:96vw; max-height:84vh; flex:1 1 auto }
#zoom.qr svg { width:60vh; height:60vh }
#zoom.barras svg { width:98vw; height:75vh }
#zoom p { margin:1vh 0 0; font:600 2.4vh system-ui,sans-serif; color:#111 }
.txt { display:flex; gap:6px; align-items:flex-start; margin-top:6px }
.txt code { font-size:11px; word-break:break-all; color:var(--mu); flex:1 }
button { font:inherit; font-size:12px; padding:3px 9px; border:1px solid var(--bd); background:#fff; border-radius:6px; cursor:pointer }
button:active { background:#eef2ff }
.info h3 { margin:0 0 8px; font-size:17px }
dl { display:grid; grid-template-columns:auto 1fr; gap:3px 12px; margin:0 0 10px; font-size:14px }
dt { color:var(--mu) } dd { margin:0; word-break:break-word }
ul { margin:6px 0; padding-left:18px; font-size:13px }
.alertas { background:var(--atbg); color:var(--at); border-radius:8px; padding:6px 8px 6px 24px; font-weight:600 }
.notas { color:var(--ok) } .confs { color:var(--mu) } .obs { color:#374151 }
.link { font-size:13px; color:var(--ac) }
details { background:var(--card); border:1px solid var(--bd); border-radius:10px; padding:10px 14px; margin-top:20px }
details > summary { cursor:pointer; font-weight:600 }
.semcod { color:var(--bad); font-weight:600 }
details.conferir { margin:0; border:1px dashed var(--at); background:var(--atbg) }
details.conferir > summary { color:var(--at) }
/*FILTRO_CSS*/</style></head><body><div class="wrap">
<h1>Pagamentos PF e Moura Dantas</h1>
<p class="sub">Vencimentos de __PERIODO__ em aberto no Mais Controle. Contas lidas: __CONTAS_LIDAS__. Boletos do maior para o menor, depois Pix. Escaneie pelo celular; no Pix montado pela chave, confira o nome que o banco mostra antes de confirmar.</p>
<div class="resumo">
  <div class="filtro" data-filtro="boleto" role="button" tabindex="0">Boletos<b id="rBol">__NB__ · R$ __TB__</b></div>
  <div class="filtro" data-filtro="pix" role="button" tabindex="0">Pix<b id="rPix">__NP__ · R$ __TP__</b></div>
  <div class="filtro" data-filtro="" role="button" tabindex="0">Total<b id="rTot">__NT__ · R$ __TT__</b></div>
  <div class="filtro" data-filtro="atencao" role="button" tabindex="0">Com atenção<b id="rAt">__NA__</b></div>
  <div class="filtro" data-filtro="pagos" role="button" tabindex="0">Marcados como pagos<b id="pagos">0 · R$ 0,00</b></div>
  <div class="baixas">Para a baixa no ERP:<button type="button" id="exportar">Baixar lista das baixas</button><button type="button" id="copiarBaixas">Copiar lista</button></div>
</div>
<!--FILTRO_HTML-->
__BOTAO_RE__
<ul class="porconta" id="porconta">__POR_CONTA__</ul>
<p id="avisoFiltro" hidden></p>
<div id="lista">__CARDS__</div>
<details id="reembolsos"__ESCONDE_RE__><summary>Reembolsos dos sócios fora da lista (__NR__ · R$ __TR__) — abra para pagar algum mesmo assim, ou ligue o botão no topo</summary>
__CARDS_RE__
</details>
<details id="excluidos" hidden><summary id="excluidosTit">Excluídos da lista</summary>
<p class="sub">Só saíram desta página e dos totais — nada foi excluído no Mais Controle. Clique em "Voltar à lista" para trazer de volta.</p>
</details>
<details><summary>Não entraram (__NF__)</summary><ul>__FORA__</ul></details>
</div>
<div id="zoom" title="clique ou Esc para fechar"></div>
<div id="modal" role="dialog" aria-modal="true"><div class="box">
  <h2>De qual conta saiu este pagamento?</h2><p id="mInfo"></p>
  <label for="mConta">Conta</label><select id="mConta"></select>
  <label for="mData">Data do pagamento</label><input type="date" id="mData">
  <div class="acoes"><button type="button" id="mCancelar">Cancelar</button><button type="button" class="ok" id="mOk">Confirmar</button></div>
</div></div>
<script>
/*FILTRO_JS*/
const K = __STORAGE__;
const CONTAS = __CONTAS__;
let marcas = {};
try { marcas = JSON.parse(localStorage.getItem(K) || "{}"); } catch (e) {}
for (const k in marcas) if (typeof marcas[k] !== "object") delete marcas[k];
function brl(c) { return (c/100).toLocaleString("pt-BR", {minimumFractionDigits:2, maximumFractionDigits:2}); }
function salvar() { try { localStorage.setItem(K, JSON.stringify(marcas)); } catch (e) {} }
function contar() {
  let n = 0, c = 0;
  document.querySelectorAll(".card").forEach(card => {
    const m = marcas[card.dataset.id];
    card.classList.toggle("feito", !!m);
    card.querySelector(".chk").checked = !!m;
    card.querySelector(".pela").textContent = m ? "pago por " + m.conta + " em " + m.data.split("-").reverse().join("/") : "";
    if (m) { n++; c += +card.dataset.centavos; }
  });
  document.getElementById("pagos").textContent = n + " · R$ " + brl(c);
  if (filtro === "pagos") filtrar();
}
const sel = document.getElementById("mConta");
(function montar() {
  const op = (c) => { const o = document.createElement("option"); o.value = c.id;
    o.textContent = c.nome + (c.saldo == null ? "" : "  (saldo R$ " + brl(Math.round(c.saldo * 100)) + ")"); return o; };
  const g1 = document.createElement("optgroup"); g1.label = "Contas de pessoas";
  const g2 = document.createElement("optgroup"); g2.label = "Outras contas";
  const vazio = document.createElement("option"); vazio.value = ""; vazio.textContent = "— escolha a conta —";
  sel.appendChild(vazio);
  CONTAS.forEach(c => (c.pf ? g1 : g2).appendChild(op(c)));
  sel.appendChild(g1); sel.appendChild(g2);
})();
const M = document.getElementById("modal");
let cardAberto = null;
// A conta do pagamento anterior vem preenchida; trocada, a nova passa a vir
// dali em diante (dono, 12/11/2026). A do primeiro do dia, ele escolhe.
let ultimaConta = "";
function hojeISO() { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10); }
try { const u = JSON.parse(localStorage.getItem(K + ":ultima") || "null");
      if (u && u.dia === hojeISO()) ultimaConta = u.id; } catch (e) {}
function abrirModal(card) {
  cardAberto = card;
  document.getElementById("mInfo").textContent = card.dataset.forn + " · R$ " + brl(+card.dataset.centavos) +
    " · venc. " + card.dataset.venc.split("-").reverse().join("/");
  sel.value = ultimaConta && CONTAS.some(c => c.id === ultimaConta) ? ultimaConta : "";
  document.getElementById("mData").value = hojeISO();
  M.className = "on"; sel.focus();
}
function fecharModal() { M.className = ""; cardAberto = null; contar(); }
document.getElementById("mCancelar").addEventListener("click", fecharModal);
M.addEventListener("click", ev => { if (ev.target === M) fecharModal(); });
document.getElementById("mOk").addEventListener("click", () => {
  const c = CONTAS.find(x => x.id === sel.value);
  const data = document.getElementById("mData").value;
  if (!c) { alert("Escolha a conta de onde saiu o pagamento."); return; }
  if (!data) { alert("Informe a data do pagamento."); return; }
  const card = cardAberto;
  marcas[card.dataset.id] = { conta: c.nome, conta_id: c.id, data: data, quando: new Date().toISOString() };
  ultimaConta = c.id;
  try { localStorage.setItem(K + ":ultima", JSON.stringify({ id: c.id, dia: hojeISO() })); } catch (e) {}
  salvar(); fecharModal();
});
document.querySelectorAll(".chk").forEach(ch => ch.addEventListener("change", ev => {
  const card = ev.target.closest(".card"), id = card.dataset.id;
  if (ev.target.checked) { ev.target.checked = false; abrirModal(card); return; }
  const m = marcas[id];
  if (m && !confirm("Desmarcar? Sai da lista de baixas (estava: " + m.conta + ").")) { ev.target.checked = true; return; }
  delete marcas[id]; salvar(); contar();
}));
function listaBaixas() {
  const linhas = [];
  document.querySelectorAll(".card").forEach(card => {
    const m = marcas[card.dataset.id]; if (!m) return;
    linhas.push({ lancamento_id: card.dataset.lanc, parte: card.dataset.parte, titulo_id: card.dataset.tpid, fornecedor: card.dataset.forn,
      valor: (+card.dataset.centavos / 100).toFixed(2), vencimento: card.dataset.venc,
      conta: m.conta, conta_id: m.conta_id, data_pagamento: m.data });
  });
  return { gerado_em: new Date().toISOString(), html: __ARQUIVO__, baixas: linhas };
}
document.getElementById("exportar").addEventListener("click", () => {
  const dados = listaBaixas();
  if (!dados.baixas.length) { alert("Nenhum pagamento marcado ainda."); return; }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(dados, null, 1)], { type: "application/json" }));
  a.download = "baixas_pf_" + hojeISO() + ".json"; a.click();
});
document.getElementById("copiarBaixas").addEventListener("click", ev => {
  const dados = listaBaixas();
  if (!dados.baixas.length) { alert("Nenhum pagamento marcado ainda."); return; }
  navigator.clipboard.writeText(JSON.stringify(dados)).then(() => { ev.target.textContent = "Copiado"; setTimeout(() => ev.target.textContent = "Copiar lista", 1200); });
});
document.addEventListener("click", ev => {
  const b = ev.target.closest("button[data-copiar]"); if (!b) return;
  navigator.clipboard.writeText(b.dataset.copiar).then(() => { const t = b.textContent; b.textContent = "Copiado"; setTimeout(() => b.textContent = t, 1200); });
});
const Z = document.getElementById("zoom");
document.addEventListener("click", ev => {
  const svg = ev.target.closest("figure.cod svg");
  if (svg) {
    const fig = svg.closest("figure"), card = svg.closest(".card");
    Z.className = "on " + (fig.classList.contains("qr") ? "qr" : "barras");
    Z.innerHTML = svg.outerHTML + "<p>" + card.querySelector("h3").textContent + " · " +
      card.querySelector(".valor").textContent + " · " + fig.querySelector("figcaption").textContent + "</p>";
    return;
  }
  if (ev.target.closest("#zoom")) Z.className = "";
});
document.addEventListener("keydown", ev => { if (ev.key === "Escape") { Z.className = ""; if (M.className) fecharModal(); } });
// Reembolsos dos sócios: o botão do topo os põe na lista ou na parte
// recolhida, sem gerar outro HTML (dono, 24/11/2026). A marca de "já paguei"
// é pela chave do lançamento, então mover o cartão não mexe nela.
function resumo() {
  const lista = document.getElementById("lista");
  let nb = 0, cb = 0, np = 0, cp = 0, na = 0; const porConta = {};
  let todos = 0;
  lista.querySelectorAll(".card").forEach(card => {
    const c = +card.dataset.centavos;
    todos++;
    if (!noPeriodo(card.dataset.venc)) return;
    if (card.dataset.grupo === "BOLETO") { nb++; cb += c; } else { np++; cp += c; }
    if (card.dataset.atencao === "1") na++;
    const pc = porConta[card.dataset.conta] || (porConta[card.dataset.conta] = [0, 0]);
    pc[0]++; pc[1] += c;
  });
  fdTexto(nb + np, todos, brl(cb + cp), fdLigado() ? " O «já paguei» e a lista das baixas continuam com todos." : "");
  document.getElementById("rBol").textContent = nb + " · R$ " + brl(cb);
  document.getElementById("rPix").textContent = np + " · R$ " + brl(cp);
  document.getElementById("rTot").textContent = (nb + np) + " · R$ " + brl(cb + cp);
  document.getElementById("rAt").textContent = na;
  const ul = document.getElementById("porconta"); ul.textContent = "";
  Object.keys(porConta).sort().forEach(k => { const li = document.createElement("li");
    li.textContent = k + ": " + porConta[k][0] + " · R$ " + brl(porConta[k][1]); ul.appendChild(li); });
}
// "Excluir da lista" (dono, 27/11/2026): tira a linha da página e dos
// totais. NÃO exclui no ERP. Vale só para ESTA geração do arquivo (como o
// botão dos reembolsos): o HTML de amanhã não pode esconder um título que
// continua em aberto (revisão de dinheiro, 27/11/2026).
const KE = K + ":excluidos:" + __ARQUIVO__ + ":" + __GERADO__;
let excluidos = {};
try { excluidos = JSON.parse(localStorage.getItem(KE) || "{}"); } catch (e) {}
let reembNaLista = true;
function arrumar() {
  const lista = document.getElementById("lista"), det = document.getElementById("reembolsos"),
        exc = document.getElementById("excluidos");
  let ne = 0, ce = 0;
  document.querySelectorAll(".card").forEach(c => {
    const fora = !!excluidos[c.dataset.id];
    c.querySelector("button.excl").textContent = fora ? "Voltar à lista" : "Excluir da lista";
    if (fora) { exc.appendChild(c); ne++; ce += +c.dataset.centavos; }
    else (c.classList.contains("reemb") && !reembNaLista ? det : lista).appendChild(c);
  });
  const porOrdem = (a, b) => +a.dataset.ordem - +b.dataset.ordem;
  [lista, det, exc].forEach(el => [...el.querySelectorAll(".card")].sort(porOrdem).forEach(c => el.appendChild(c)));
  let n = 0;
  document.querySelectorAll("#lista .card, #reembolsos .card").forEach(c => c.querySelector(".num").textContent = ++n);
  det.hidden = !det.querySelector(".card");
  exc.hidden = !ne;
  document.getElementById("excluidosTit").textContent = "Excluídos da lista (" + ne + " · R$ " + brl(ce) + ")";
  resumo(); filtrar();
}
function aplicarReembolsos(naLista) { reembNaLista = naLista; arrumar(); }
document.addEventListener("click", ev => {
  const b = ev.target.closest("button.excl"); if (!b) return;
  const card = b.closest(".card"), id = card.dataset.id;
  if (excluidos[id]) { delete excluidos[id]; }
  else {
    if (marcas[id]) { alert("Esta linha está marcada como paga e vai para a lista de baixas. Desmarque o \"já paguei\" antes de excluir."); return; }
    if (!confirm("Tirar " + card.dataset.forn + " · R$ " + brl(+card.dataset.centavos) +
                 " desta lista?\n\nSó sai desta página e dos totais. NÃO exclui no Mais Controle.")) return;
    excluidos[id] = new Date().toISOString();
  }
  try { localStorage.setItem(KE, JSON.stringify(excluidos)); } catch (e) {}
  arrumar();
});
// Os cartões do topo filtram a lista (dono, 27/11/2026); clicar de novo, ou
// em Total, mostra tudo.
let filtro = "";
const NOMES_FILTRO = { boleto: "boletos", pix: "Pix", atencao: "com atenção", pagos: "marcados como pagos" };
function filtrar() {
  let n = 0;
  document.querySelectorAll("#lista .card, #reembolsos .card").forEach(c => {
    const ok = noPeriodo(c.dataset.venc) && (!filtro || (filtro === "boleto" && c.dataset.grupo === "BOLETO") ||
      (filtro === "pix" && c.dataset.grupo !== "BOLETO") || (filtro === "atencao" && c.dataset.atencao === "1") ||
      (filtro === "pagos" && !!marcas[c.dataset.id]));
    c.classList.toggle("oculto", !ok); if (ok) n++;
  });
  document.querySelectorAll(".resumo div.filtro").forEach(d => d.classList.toggle("ativo", !!filtro && d.dataset.filtro === filtro));
  const av = document.getElementById("avisoFiltro");
  av.hidden = !filtro;
  av.textContent = filtro ? "Mostrando só " + NOMES_FILTRO[filtro] + " (" + n + "). Clique no mesmo cartão do topo, ou em Total, para ver tudo." : "";
}
document.querySelectorAll(".resumo div.filtro").forEach(d => {
  const usar = () => { filtro = (filtro === d.dataset.filtro) ? "" : d.dataset.filtro; filtrar();
    document.getElementById("lista").scrollIntoView({ behavior: "smooth", block: "start" }); };
  d.addEventListener("click", usar);
  d.addEventListener("keydown", ev => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); usar(); } });
});
const TOG = document.getElementById("togRe");
if (TOG) {
  // A escolha vale só para ESTA geração do arquivo: recarregar a página a
  // mantém, gerar de novo abre como a caixa do app mandou (revisão de
  // dinheiro, 24/11/2026 — senão o total mostraria o que a tela diz que saiu).
  const KR = K + ":reemb:" + __ARQUIVO__ + ":" + __GERADO__;
  try { const v = localStorage.getItem(KR); if (v !== null) TOG.checked = v === "1"; } catch (e) {}
  TOG.addEventListener("change", () => {
    try { localStorage.setItem(KR, TOG.checked ? "1" : "0"); } catch (e) {}
    aplicarReembolsos(TOG.checked);
  });
  reembNaLista = TOG.checked;
}
arrumar();
contar();
fdLigar(() => { resumo(); filtrar(); });
</script></body></html>''')
