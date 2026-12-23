# -*- coding: utf-8 -*-
"""
Separa PDFs (uma página = um arquivo) e renomeia os comprovantes.

Modelo de nome PADRÃO:

  - com Descrição/Observação (centro de custo + OC/NF):  VALOR - DESCRIÇÃO - DATA
  - aporte/distribuição/transferência:                   VALOR - QUEM PAGOU PARA QUEM RECEBEU - DATA
  - PIX sem descrição (fornecedor):                       VALOR - QUEM RECEBEU - DATA

Também aceita um modelo personalizado escrito com as palavras-chave
VALOR, DESCRIÇÃO, DATA, PAGADOR e RECEBEDOR (ex.: "DATA - VALOR - RECEBEDOR").

Cobre SICOOB (PIX / Boleto / Convênio) e Inter (PIX / Pagamento / Boleto-Guia).
Todos os arquivos renomeados vão para UMA pasta só.
"""
import os
import re
import queue
import threading
from pathlib import Path

import util

MODELO_PADRAO = "VALOR - DESCRIÇÃO - DATA"

_sem_acento = util.sem_acento
_fmt_dur = util.fmt_dur


# ------------------------------------------------------------ extração
def _linhas(t): return [l.rstrip() for l in t.splitlines()]

def detectar(t):
    u = t.upper()
    # O Pix do Sicoob vem ANTES do "PIX ENVIADO": o Sicoob também escreve
    # "Tipo Pagamento Pix enviado", e com a ordem antiga todo Pix do Sicoob
    # desse tipo virava Inter e saía sem valor, sem pagador e sem recebedor
    # (8 dos 368 comprovantes reais de 10 e 11/09/2026).
    if 'EFETIVAÇÃO DE PAGAMENTO PIX' in u or 'EFETIVACAO DE PAGAMENTO PIX' in u: return ('SICOOB', 'PIX')
    if 'PIX ENVIADO' in u: return ('INTER', 'PIX')
    if 'PAGAMENTO REALIZADO' in u: return ('INTER', 'PGTO')
    if 'PAGAMENTO DE BOLETO' in u: return ('SICOOB', 'BOLETO')
    if 'PAGAMENTO DE CONVÊNIO' in u or 'PAGAMENTO DE CONVENIO' in u: return ('SICOOB', 'CONVENIO')
    if 'SICOOB' in u and re.search(r'COMPROVANTE\s+DE\s+TRANSFER', u):
        return ('SICOOB', 'TRANSF')
    return ('?', '?')

# O comprovante comum do Sicoob (boleto, Pix, convênio, transferência) põe o
# rótulo e o valor na mesma linha SEM dois-pontos: "Pago R$ 1.234,56",
# "Valor R$ 1.000,00", "Pagamento 08/09/2026", "Observação OBRA QD 12 ...".
# Os padrões antigos exigiam ":" e, medido nos 368 comprovantes reais de 10 e
# 11/09/2026, 236 do Sicoob saíam sem valor ou sem descrição — o nome caía no
# recebedor ou virava "SEM VALOR". Os padrões com ":" continuam na frente,
# então quem já era lido certo continua lido do mesmo jeito.
# "R[S$]" porque o OCR lê o cifrão como S com frequência.
_DIN = r'R\s?[S$]\$?\s*([\d\.]+,\d{2})'


def _valor(t):
    # sem o (?i) o comprovante de tributo/DARF do Sicoob, que escreve
    # "VALOR TOTAL: R$ 240,22" em caixa alta, saía sem valor nenhum
    for pat in [r'(?i)Valor\s+total\s*:?\s*R\$\s*([\d\.]+,\d{2})',
                r'(?i)Valor\s*:\s*R\$\s*([\d\.]+,\d{2})',
                r'(?i)Pago\s*:\s*R\$\s*([\d\.]+,\d{2})',
                # sem dois-pontos (Sicoob comum): o PAGO vem antes do Valor
                # porque no boleto é ele que carrega juros e desconto
                r'(?im)^\s*Pago\s*:?\s*' + _DIN,
                r'(?im)^\s*Valor(?:\s+total)?\s*:?\s*' + _DIN,
                # o valor sozinho na linha. Até 2 sinais antes do R$ porque o
                # OCR lê o ícone do Pix do Inter como aspas ("“ R$ 10.000,00"):
                # medido nas fotos e escaneados de 37 comprovantes reais, era
                # a causa de TODOS os Pix do Inter que saíam "SEM VALOR"
                r'(?m)^\s*[^\w\s]{0,2}\s*' + _DIN + r'\s*$']:
        m = re.search(pat, t)
        if m: return m.group(1)
    return None


# Número de dinheiro em qualquer grafia: "1.234,56", "1234,56" e também a
# americana que alguns bancos digitais escrevem ("41.48", "1,400.00" — o Pix
# da Next). Sempre com 2 casas: "1.500" sem centavos é ambíguo e fica fora.
_NUM = r'(\d{1,3}(?:[.,]\d{3})*[.,]\d{2}|\d+[.,]\d{2})(?!\d)'

# Rótulos de dinheiro, do mais ao menos específico. "Valor do pagamento"
# antes de "Valor": no comprovante de imposto da Next a mesma linha traz
# "Valor principal", "Juros", "Multa" e, no fim, o que foi PAGO.
_ROTULOS_VALOR = [
    r'Valor\s+(?:do\s+|da\s+)?(?:pagamento|pago|cobrado|debitado|'
    r'transa[çc][ãa]o|transfer[êe]ncia|pix|opera[çc][ãa]o)',
    r'Total\s+(?:pago|debitado|cobrado|a\s+pagar)',
    r'Valor\s+(?:total|l[íi]quido)',
    r'Quantia|Import[âa]ncia|Montante',
    # "Valor:" sozinho — e não "Valor original:", "Valor principal:", que
    # são o que o boleto valia ANTES de juros e desconto.
    r'Valor',
]


def _numero_br(texto) -> str | None:
    """"1,400.00" -> "1.400,00"; "41.48" -> "41,48"; BR passa intacto."""
    t = (texto or "").strip()
    if re.fullmatch(r'\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}', t):
        return t
    if re.fullmatch(r'\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2}', t):
        inteiro, centavos = t.replace(",", "").split(".")
        return f"{int(inteiro):,}".replace(",", ".") + "," + centavos
    return None


def _valor_generico(t):
    """Para o comprovante de um banco que os padrões acima não conhecem.

    1. Um rótulo de dinheiro (lista acima) seguido do número, em qualquer
       lugar da linha, com ou sem "R$", com ou sem ":", em qualquer grafia.
    2. Não havendo rótulo: o único valor com "R$" diferente de zero do
       comprovante. Mais de um valor diferente e nenhum rótulo é dúvida —
       e dúvida sai "SEM VALOR", nunca um chute."""
    for rotulo in _ROTULOS_VALOR:
        # [ \t] e não \s: o número tem de estar na MESMA linha do rótulo.
        # Atravessando a quebra, no OCR em colunas "Valor pago:" casava com o
        # número do rótulo de CIMA (o valor original).
        pat = (r'(?i)(?<![\w])(?:' + rotulo + r')(?![ \t]*(?:original|principal|'
               r'base|bruto|unit|da\s+parcela|do\s+documento))'
               r'(?:[ \t]*\(R\$\))?[ \t]*:?[ \t]*(?:R\s?[S$]\$?[ \t]*)?' + _NUM)
        for m in re.finditer(pat, t):
            v = _numero_br(m.group(1))
            if v and v not in ("0,00",):
                return v
    v = _valor_em_colunas(t)
    if v:
        return v
    achados = set()
    for linha in t.splitlines():
        for m in re.finditer(r'R\s?[S$]\$?\s*' + _NUM, linha):
            # o que vem ANTES do número na linha diz o que ele é
            if not _NAO_E_O_PAGO.search(linha[:m.start()]):
                achados.add(_numero_br(m.group(1)))
    achados -= {None, "0,00"}
    return achados.pop() if len(achados) == 1 else None


def _valor_pago_explicito(t):
    """"Valor do pagamento: R$ 1.701,20" / "Valor pago" / "Total pago", na
    mesma linha do número. None quando não há, ou quando há dois diferentes
    (aí não é com esse rótulo que se decide)."""
    pat = (r'(?i)(?<![\w])(?:Valor[ \t]+(?:do[ \t]+)?(?:pagamento|pago)|'
           r'Total[ \t]+pago)[ \t]*:?[ \t]*(?:R\s?[S$]\$?[ \t]*)?' + _NUM)
    achados = {_numero_br(m.group(1)) for m in re.finditer(pat, t)}
    achados -= {None, "0,00"}
    return achados.pop() if len(achados) == 1 else None


def _valor_em_colunas(t):
    """Imagem lida pelo OCR em colunas: "Valor:" sozinho numa linha, e o
    número só lá embaixo, no bloco dos valores — o primeiro número de
    dinheiro (com ou sem R$) depois do rótulo é o dele. Campos vazios do
    banco ("-") somem no OCR, então casar o 3º rótulo com o 3º valor erraria;
    o PRIMEIRO rótulo de dinheiro com o PRIMEIRO número não erra."""
    linhas = [l.strip() for l in t.splitlines() if l.strip()]
    # Todo rótulo de dinheiro SOLTO, na ordem do texto (inclusive juros,
    # multa, valor original). Só se o PRIMEIRO deles for o do valor pago é
    # que o primeiro número lhe pertence; se antes dele vier "Valor
    # original:" ou "Juros:", o primeiro número é desses — e aí, SEM VALOR.
    dinheiro = re.compile(
        r'(?i)^(?:valor\b.*|total\b.*|pago|quantia|import[âa]ncia|montante|'
        r'juros\b.*|multa\b.*|desconto|abatimento|tarifa)\s*(?:\(R\$\))?\s*:?$')
    pago = re.compile(r'(?i)^(?:' + '|'.join(_ROTULOS_VALOR)
                      + r')\s*(?:\(R\$\))?\s*:?$')
    soltos = [i for i, l in enumerate(linhas) if dinheiro.match(l)]
    if not soltos:
        return None
    i = soltos[0]
    if not pago.match(linhas[i]) or _NAO_E_O_PAGO.search(linhas[i]):
        return None
    for seguinte in linhas[i + 1:i + 40]:
        m = re.fullmatch(r'(?:R\s?[S$]\$?\s*)?' + _NUM, seguinte)
        if m:
            v = _numero_br(m.group(1))
            return v if v and v != "0,00" else None
    return None


#: Dinheiro que aparece no comprovante e NÃO é o que saiu da conta.
_NAO_E_O_PAGO = re.compile(
    r'(?i)\b(?:original|principal|multa|juros|desconto|abatimento|'
    r'bonifica\w*|tarifa|saldo|limite|m[íi]nimo|encargo|acr[ée]scimo|iof)\b')

def _data(t):
    # o Inter escreve o dia da semana antes da data ("Sexta, 31/07/2026" e
    # também "Segunda-feira, ..."), por isso a folga generosa antes do dígito
    for pat in [r'(?i)Data\s+d[eo]\s+pagamento[^\d]{0,24}(\d{2}/\d{2}/\d{4})',
                r'(?i)Realizado\s*:\s*(\d{2}/\d{2}/\d{4})',
                # Sicoob comum, sem dois-pontos. "Pagamento" antes de
                # "Realizado": num boleto agendado o Realizado é o dia do
                # agendamento, e a data que vale é a do pagamento. Sem estes,
                # o que sobrava era o carimbo da IMPRESSÃO no topo da página
                # ("10/09/2026 15:06:02"), e o nome saía com o dia errado.
                r'(?im)^\s*Pagamento\s*:?\s*(\d{2}/\d{2}/\d{4})',
                r'(?im)^\s*Realizado\s*:?\s*(\d{2}/\d{2}/\d{4})',
                r'(?i)Data\s+d[oe]\s+lan[çc]amento\s*:?\s*(\d{2}/\d{2}/\d{4})']:
        m = re.search(pat, t)
        if m: return m.group(1)
    return None

def _data_generica(t):
    """Último recurso, como `_valor_generico`: os rótulos dos bancos
    digitais (Next e afins). Fora de `_data` porque lá eles mudariam a
    escolha do layout e trocariam a data que o impresso já lia certo."""
    for pat in [r'(?i)Data\s+da\s+(?:opera[çc][ãa]o|transa[çc][ãa]o|'
                r'transfer[êe]ncia)\s*:?\s*(\d{2}/\d{2}/\d{4})',
                r'(?im)^\s*Data\s*:\s*(\d{2}/\d{2}/\d{4})']:
        m = re.search(pat, t)
        if m: return m.group(1)
    return None


def _nome_apos(t, rotulo):
    i = t.find(rotulo)
    if i < 0: return None
    # "Nome pagador:" é OUTRO campo (o boleto da Next o põe logo depois do
    # bloco do beneficiário): pulá-lo, senão o recebedor saía "pagador: ...".
    m = re.search(r'Nome(?:/Raz[ãa]o\s*[Ss]ocial)?(?!\s*(?:d[oa]\s+)?pagador)'
                  r':?\s*(.+)', t[i:])
    return m.group(1).strip() if m else None

RE_TRIBUTO = re.compile(
    r"\bPAGAMENTO\s+(?:DARF|DAS|GPS|FGTS|GRU|GNRE|DAM|IPVA|ITBI|TRIBUTOS?)\b",
    re.I)


# Os rótulos do comprovante comum do Sicoob, para saber quando a linha vizinha
# da Observação é OUTRO campo e não a continuação do texto dela.
RE_ROTULO_SICOOB = re.compile(
    r"(?i)^\s*(?:Situa[çc][ãa]o|OUVIDORIA|SICOOB|SISBR|COMPROVANTE|Valor|Pago|"
    r"Datas?\b|Valores|Vencimento|Pagamento|Realizado|Documento|Desconto|Juros|"
    r"Outr[oa]s|C[óo]digo|N[úu]mero|Conv[êe]nio|Cooperativa|Conta|Cliente|"
    r"Linha|Nosso|Tipo|Natureza|D[ée]bito|Cr[ée]dito|Benefici|Pagador|"
    r"Destinat|Nome|v\d)")


def _texto_livre(l) -> bool:
    l = (l or "").strip()
    return (sum(ch.isalpha() for ch in l) >= 2 and not l.endswith(":")
            and not _lixo(l) and not RE_ROTULO_SICOOB.match(l))


def _observacao_quebrada(L, i):
    """A observação de duas linhas do Sicoob, com o rótulo sozinho na linha
    `i`: junta a linha de cima e a de baixo quando AS DUAS são texto livre.
    Uma só não basta — no bloco de rótulos do layout impresso a vizinha é
    outro rótulo, e juntar metade seria inventar descrição."""
    antes = L[i - 1].strip() if i > 0 else ""
    depois = L[i + 1].strip() if i + 1 < len(L) else ""
    if _texto_livre(antes) and _texto_livre(depois):
        return f"{antes} {depois}"
    return None


RE_DESC_COM_DOIS_PONTOS = re.compile(
    r'(?:Descri[çc][ãa]o|Observa[çc][ãa]o|Hist[óo]rico|Mensagem|'
    r'Coment[áa]rio|Informa[çc](?:[ãa]o|[õo]es)\s+(?:adicionais|ao\s+recebedor|'
    r'para\s+o\s+recebedor|do\s+pagador))\s*:\s*(.*)', re.I)

#: "Descrição: -", "Observação: —", "Mensagem: N/A": o banco escreveu o campo
#: VAZIO. Não é descrição — sem isto o arquivo saía "SEM VALOR - -.pdf".
RE_DESC_VAZIA = re.compile(r'^[\s\-–—_.]*$|^(?:n/?a|nenhum[a]?|sem\s+descri\w*)$',
                           re.I)
RE_DESC_SEM_DOIS_PONTOS = re.compile(
    r'(?:Descri[çc][ãa]o|Observa[çc][ãa]o)(?=\s|$)\s*(.*)')
RE_CONECTIVO = re.compile(r'(?i)d[aeo]s?\b')

#: Linha que é só dinheiro, data ou % — o VALOR de outro rótulo, que o OCR
#: em colunas pôs ao lado do "Descrição:" solto. Nunca é descrição. Número
#: inteiro solto ("5587") continua valendo, como sempre valeu: é a OC.
RE_SO_NUMERO = re.compile(
    r'\s*(?:R\s?[S$]\$?\s*[\d.,]+|\d{1,3}(?:[.,]\d{3})*[.,]\d{2}'
    r'|\d{2}/\d{2}/\d{2,4}.*|\d+(?:[.,]\d+)?\s*%)\s*')


def _descricao(t, banco):
    if banco == 'INTER':
        m = re.search(r'(?m)^\s*Descri[çc][ãa]o\s*:?[ \t]+(.+)', t)
        if m and not RE_DESC_VAZIA.match(m.group(1)):
            return m.group(1).strip() or None
    L = _linhas(t)
    for i, l in enumerate(L):
        # Com ou sem ":". O comprovante comum do Sicoob escreve "Observação OBRA
        # EXEMPLO QD 12 LT 07 NF 1234 OC 5678", sem dois-pontos, e a exigência do
        # ":" jogava fora justamente a descrição com centro de custo e OC —
        # 144 dos 368 comprovantes reais de 10 e 11/09/2026 tinham esse
        # formato. "Histórico" é o nome que outros bancos dão ao mesmo campo.
        # SEM ":" o rótulo só vale na grafia em que o banco o escreve
        # ("Observação", "Descrição") e sem "de/do/da" logo depois: senão
        # "Histórico de pagamentos da conta" ou "Descrição do pagamento", que
        # são frases do comprovante, viravam a descrição do arquivo.
        linha = l.strip()
        m = RE_DESC_COM_DOIS_PONTOS.match(linha)
        dois_pontos = bool(m)
        if not m:
            m = RE_DESC_SEM_DOIS_PONTOS.match(linha)
            if m and RE_CONECTIVO.match(m.group(1)):
                m = None
        if m:
            resto = m.group(1).strip()
            # Só o campo PREENCHIDO com traço; vazio na linha é o rótulo com
            # o texto na linha de baixo, que o trecho abaixo já sabe ler.
            if dois_pontos and resto and RE_DESC_VAZIA.match(resto):
                continue           # campo vazio: procura outro rótulo
            if resto and (dois_pontos or not RE_LIXO_NOME.match(resto)):
                return resto
            if not dois_pontos:
                # Rótulo sozinho e SEM ":". No Sicoob é a observação de DUAS
                # linhas: o rótulo fica centrado entre elas, uma acima e outra
                # abaixo ("OBRA EXEMPLO QD 9 LT 99 DEVOLUÇÃO…" / "Observação" /
                # "CS 02"), e é assim que o pdfplumber e o OCR a devolvem.
                if banco == 'SICOOB':
                    junto = _observacao_quebrada(L, i)
                    if junto:
                        return junto
                # Fora isso, no layout impresso (e no OCR que lê a coluna de
                # rótulos inteira antes da de valores) ele é só mais um
                # rótulo do bloco, e a linha vizinha é outro rótulo — "Quem
                # pagou", "Nome" — que viraria a descrição.
                continue
            # A descrição longa do Pix quebra em volta do rótulo: "... NF 1616
            # OC" / "Descrição:" / "5587". Só o número de baixo (como era) ou
            # só o texto de cima perdem metade — e é a OC que o casamento usa.
            acima = L[i - 1].strip() if i > 0 else ''
            abaixo = L[i + 1].strip() if i + 1 < len(L) else ''
            if _texto_livre(acima) and re.fullmatch(r'\d{1,8}', abaixo) \
                    and re.search(r'(?i)\b(?:OC|NF|LT|QD)$', acima):
                return f"{acima} {abaixo}"
            # rótulo sozinho na linha: o valor pode estar na linha vizinha —
            # mas só se a vizinha for texto de verdade, e não outro rótulo
            for viz in (L[i + 1].strip() if i + 1 < len(L) else '',
                        L[i - 1].strip() if i > 0 else ''):
                if viz and not viz.endswith(':') and not _lixo(viz) \
                        and not RE_SO_NUMERO.fullmatch(viz):
                    return viz
            return None
    # tributo/guia não tem campo de descrição: o tipo do pagamento é o que
    # sobra para identificar o comprovante ("PAGAMENTO DARF")
    m = RE_TRIBUTO.search(t)
    return m.group(0).strip() if m else None

def _limpar_empresa(nome):
    if not nome: return ''
    nome = _sem_rotulo(nome)
    if _lixo(nome):            # rótulo técnico (CPF/CNPJ, Instituição...) não é nome
        return ''
    nome = re.sub(r'\b(LTDA|SPE|S/?A|S\.A|EIRELI|ME|EPP)\b\.?', '', nome, flags=re.I)
    return re.sub(r'\s+', ' ', nome).strip(' .-')

def _conta_do_bloco(t, bloco):
    """Quem está na conta de um bloco ("Débito"/"Crédito") da transferência
    do Sicoob: `Conta 00.000-0 / EMPRESA EXEMPLO LTDA`, até 3 linhas abaixo
    do título do bloco. A âncora é o BLOCO porque a linha "Conta" aparece
    duas vezes, uma para quem pagou e outra para quem recebeu.

    É a mesma leitura de `baixar_comprovantes.nome_final.favorecido_do_
    comprovante`, repetida aqui de propósito: aquele módulo vive de outro
    ciclo (a aba Baixar) e importá-lo para dentro do parser do Renomear
    amarraria as duas abas por um detalhe de layout.

    Linhas em branco não contam: o OCR põe uma entre cada campo, e com elas
    a "Conta" do bloco caía fora das 3 linhas olhadas — as 4 transferências
    lidas por OCR no benchmark saíam "SEM DESCRICAO"."""
    L = [l.strip() for l in t.splitlines() if l.strip()]
    for i, l in enumerate(L):
        if re.fullmatch(bloco, l, re.I):
            for seguinte in L[i + 1:i + 4]:
                m = re.match(r'Conta\s+[\d.\-]+\s*/\s*(.+)', seguinte)
                if m:
                    return m.group(1).strip()
    return None


def _campos_rotulado(t):
    """Layout clássico: cada rótulo traz o valor NA MESMA LINHA
    (ex.: 'Descrição CENTRO DE CUSTO QD 26A LT 10 OC 1234')."""
    banco, tipo = detectar(t)
    v = _valor(t); d = _data(t); desc = _descricao(t, banco)
    if banco == 'INTER':
        pag = _nome_apos(t, 'Quem pagou'); dest = _nome_apos(t, 'Quem recebeu')
    else:
        # "Dados do pagador/recebedor" é o bloco dos bancos digitais (Next e
        # afins) — vem ANTES de "Pagador", que casaria dentro dele.
        pag = _nome_apos(t, 'Dados do pagador') or _nome_apos(t, 'Pagador')
        dest = (_nome_apos(t, 'Dados do recebedor')
                or _nome_apos(t, 'Destinat') or _nome_apos(t, 'destinatário')
                or _nome_apos(t, 'Beneficiário')
                or _nome_apos(t, 'Beneficiario'))
        if tipo == 'TRANSF' or not dest:
            # transferência entre contas: não há "Pagador" nem "Destinatário",
            # só os blocos Débito e Crédito — sem isto os 11 comprovantes
            # desse tipo saíam "SEM VALOR - SEM DESCRICAO". Também sem o
            # tipo: o psm 6 do Tesseract às vezes nem lê o cabeçalho
            # "COMPROVANTE DE TRANSFERÊNCIA", e a linha "Crédito" sozinha só
            # existe nesse layout.
            pag = pag or _conta_do_bloco(t, r'D[ée]bito')
            dest = dest or _conta_do_bloco(t, r'Cr[ée]dito')
        if tipo == 'CONVENIO' and not dest:
            # o convênio não tem recebedor com nome; quem recebe é o próprio
            # convênio ("Convênio CONCESSIONARIA GO"), que é o que identifica a conta
            m = re.search(r'(?im)^\s*Conv[êe]nio\s*:?[ \t]+(\S.*?)\s*$', t)
            dest = m.group(1) if m else None
    return dict(banco=banco, tipo=tipo, valor=v, data=d, desc=desc, pag=pag, dest=dest)


# rótulo com o valor colado na mesma linha -> layout clássico ("rotulado").
# No layout "impresso" o rótulo fica sozinho na linha e o valor vem só depois,
# num bloco separado. Fora da lista: "Nome", porque o Sicoob impresso tem
# "Nome Fantasia:" e "Nome/Razão Social:" — rótulos que parecem ter valor.
RE_ROTULO_INLINE = re.compile(
    r'(?mi)^[ \t]*(?:Descri[çc][ãa]o|Observa[çc][ãa]o|Data\s+do\s+pagamento|'
    r'Valor\s+total)\s*:?[ \t]+(\S.*?)[ \t]*$')
# "Pago R$ 1.150,00" / "Valor R$ 11.000,00": o dinheiro com o rótulo na mesma
# linha também é layout clássico. É o que decide a transferência do Sicoob,
# que não tem Descrição nem Data do pagamento.
RE_DINHEIRO_INLINE = re.compile(r'(?mi)^[ \t]*(?:Pago|Valor)\s*:?[ \t]+R\s?[S$]')


def _tem_rotulo_inline(t) -> bool:
    """True se algum rótulo traz o valor na MESMA linha (layout clássico).
    Um 'valor' que é só outro rótulo (termina em ':') não conta."""
    return any(m.group(1) and not m.group(1).endswith(":")
               for m in RE_ROTULO_INLINE.finditer(t)) \
        or bool(RE_DINHEIRO_INLINE.search(t))


def campos(t):
    """Extrai os campos escolhendo o parser pelo LAYOUT — não pelo banco.

    O comprovante do Inter (PIX e Pagamento) traz 'Sobre a transação' e
    'Banco Inter' mesmo quando é o layout clássico, então detectar o banco
    não serve para escolher o parser: o que separa os dois layouts é o
    rótulo trazer (ou não) o valor na mesma linha.
    """
    rot = _campos_rotulado(t)
    imp = _campos_impresso(t)
    tem_rotulo = _tem_rotulo_inline(t)
    if tem_rotulo and rot['valor'] and (rot['desc'] or rot['dest']):
        escolhido, reserva = rot, imp
    elif imp and imp['valor']:
        escolhido, reserva = imp, rot
    else:
        escolhido, reserva = rot, imp
    if reserva:                # completa só o que é objetivo e sem ambiguidade
        for campo in ('valor', 'data'):
            if not escolhido.get(campo):
                escolhido[campo] = reserva.get(campo)
    # Banco que nenhum dos dois leitores conhece (Next, PagBank, C6...): a
    # leitura genérica entra SÓ aqui, no fim. Mais cedo ela mudava qual
    # leitor era escolhido, e comprovante que já saía certo perdia a
    # descrição (medido em 900 comprovantes reais desta máquina).
    # O valor PAGO dito com todas as letras ("Valor do pagamento: R$ X",
    # "Valor pago", "Total pago") manda sobre o "Valor:" do boleto, que é o
    # de face: num boleto pago com juros os dois diferem, e o nome com o de
    # face faria o Anexar casar com o título errado. Mesma linha só.
    pago = _valor_pago_explicito(t)
    if pago and pago != escolhido.get('valor'):
        escolhido['valor'] = pago
    # "0,00" nunca é o valor de um pagamento: é a Multa ou o Desconto que
    # sobrou sozinho na linha. Melhor procurar de novo do que nomear "0,00".
    if escolhido.get('valor') and not escolhido['valor'].strip("0.,"):
        escolhido['valor'] = None
    if not escolhido.get('valor'):
        escolhido['valor'] = _valor_generico(t)
    if not escolhido.get('data'):
        escolhido['data'] = _data_generica(t)
    # Imagem de banco desconhecido lida em colunas: há um rótulo "Descrição:"
    # solto e nenhum leitor achou o texto dele. Só com o rótulo presente —
    # sem ele, uma linha com "QD 12 LT 5" pode ser o ENDEREÇO de alguém.
    if not escolhido.get('desc') and not imp:
        escolhido['desc'] = _desc_em_colunas(t)
    return escolhido


# --------------------------------------------- layout "impresso" (2026)
# Sicoob Internet Banking e Inter novos geram o comprovante como página
# impressa: rótulos e valores vêm em blocos separados (e o PDF muitas
# vezes nem tem camada de texto — aí entra o OCR).
# até 2 sinais antes do R$: o OCR lê o ícone do Pix do Inter como aspas (ver `_valor`)
RE_DIN_L = re.compile(r"^\s*[^\w\s]{0,2}\s*R[S$]?\$?\s*([\d\.]+,\d{2})\s*$")
RE_DATA_HORA = re.compile(r"(\d{2}/\d{2}/\d{4})\s+(?:[àa]s\s+)?\d{2}[:h]\d{2}")
RE_DATA_SO = re.compile(r"^(\d{2}/\d{2}/\d{4})$")
RE_CNPJ_L = re.compile(r"\d{2}[\.\s]?\d{3}[\.\s]?\d{3}\s?/\s?\d{4}\s?-\s?\d{2}")
RE_DESC_SITE = re.compile(r"\b(QD|LT|OC|NF|UC|LOTE|APORTE|DISTRIBUI\w*|REF)\b")
# centro de custo / OC / NF valem mais que APORTE|DISTRIBUI|REF, que também
# aparecem em razão social ("FORNECEDOR DISTRIBUIDORA DE MAT") e roubavam a
# vez da observação verdadeira ("CENTRO DE CUSTO QD 18 LT 8 OC 1234")
RE_DESC_FORTE = re.compile(r"\b(QD|LT|OC|NF|UC|LOTE)\b")
# o comprovante "impresso" vira curvas vetoriais e o OCR come os espaços do
# centro de custo: "TB 21 QD 51 LT 23 C 282 M 3" chega "TB21QD51LT23C282M3".
# Sem \b nenhuma regra acima reconhece isso — daí esta versão "colada".
RE_DESC_COLADO = re.compile(r"(?:QD|LT|OC|NF)\s*\d", re.I)
# token único, sem espaço, misturando letra e número: candidato a código
RE_COD_COLADO = re.compile(r"^(?=[^\d]*\d)(?=[^A-Za-z]*[A-Za-z])[A-Za-z0-9]{8,}$")
RE_ID_LONGO = re.compile(r"^[A-Za-z0-9\-]{20,}$")
# rótulo que às vezes vem grudado na descrição — sai do nome do arquivo
RE_ROTULO_DESC = re.compile(
    r"^\s*(?:Descri[çc][ãa]o|Observa[çc][ãa]o|Hist[óo]rico)\s*:?\s*", re.I)
# linhas que NUNCA servem como descrição/nome de quem pagou ou recebeu:
# são rótulos técnicos do comprovante (foi daí que saíram nomes de arquivo
# como "Instituição Banco Inter" e "Autenticação <código>")
# o \b em todas as alternativas é o que impede engolir nome de verdade
# ("Contabilidade XYZ" não é o rótulo "Conta")
RE_LIXO_NOME = re.compile(
    r"^\s*(?:Institui[çc][ãa]o\b|CPF\s*/?\s*CNPJ\b|CPF\b|CNPJ\b|Ag[êe]ncia\b|"
    r"Conta\b|Autentica[çc][ãa]o\b|Identificador\b|ID\b|C[óo]digo\s+de\s+barras\b|"
    r"Canal\b|Banco\s+cedente\b|Data\s+d[ao]\s+\w+|Hor[áa]rio\b|"
    r"N[úu]mero\s+do\s+documento\b|Valor\b|Tipo\b|Comprovante\b|"
    r"Sobre\s+a\s+transa|Quem\s+(?:pagou|recebeu)\b)",
    re.I)


RE_ROTULO_NOME = re.compile(r"^\s*Nome(?:/Raz[ãa]o\s*Social)?\s*:?\s*", re.I)


def _sem_rotulo(l) -> str:
    """Tira o rótulo grudado no começo da linha ('Nome X' -> 'X')."""
    l = RE_ROTULO_NOME.sub("", (l or "").strip())
    return RE_ROTULO_DESC.sub("", l).strip()


def _espacar_token(t) -> str:
    if not RE_COD_COLADO.match(t) or not RE_DESC_COLADO.search(t):
        return t
    return re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", t)


def _espacar_codigo(s) -> str:
    """'TB21QD51LT23C282M3' -> 'TB 21 QD 51 LT 23 C 282 M 3'.

    Vale por palavra, então também conserta a descrição meio colada
    ('DONA MORENA QD 18LT811B1C259M5'). Só mexe em palavra longa que misture
    letra e número E tenha cara de centro de custo; texto normal passa
    intacto. Isso importa para o casamento: o matcher procura 'QD <n> LT <n>'
    e, sem os espaços que o OCR comeu, ele não enxerga o centro de custo."""
    s = (s or "").strip()
    if not s or not RE_DESC_COLADO.search(s):
        return s
    return " ".join(_espacar_token(t) for t in s.split())


# O OCR estraga o centro de custo de três jeitos, medidos nas fotos e
# escaneados de 37 comprovantes reais: come o espaço entre o lote e o rótulo
# ("12BLT 07"), lê o O do OC como zero e o C como € ("0€ 1234", "0C 5678") e
# cola a sigla da obra no número ("AB12"). Sem o "OC 1234" o matcher não acha
# a OC (`OC\s*(\d+)`), que é o sinal mais forte do casamento.
RE_OC_TORTO = re.compile(r"(?<![A-Za-z0-9])[0O]€?[C€](?=\s*\d{3,})")
# só depois de número, ou do número com a letra do lote ("12BLT 07"): "VOLT
# 220" é palavra, e virava "VO LT 220"
RE_ROTULO_GRUDADO = re.compile(r"(?:(?<=\d)|(?<=\d[A-Z]))(QD|LT)(?=\s*\d)")
RE_SIGLA_NUMERO = re.compile(r"\b([A-Z]{2,4})(\d+)\b")
# e o psm 6 lê o Q do QD como G ou O ("GD 12B", "OD 12B")
RE_QD_TORTO = re.compile(r"(?<![A-Za-z0-9])[GO0]D(?=\s*\d)")


def _corrigir_codigo_ocr(s) -> str:
    """Desfaz os estragos acima — só em descrição que JÁ tem cara de centro
    de custo (QD/LT), para não inventar nada num texto comum; o QD torto só
    com um LT ao lado. Fica fora do `_espacar_codigo` de propósito: aquele a
    aba Contratos importa."""
    if not s or not re.search(r"(?:QD|LT)\s*\d", s):
        return s
    if re.search(r"LT\s*\d", s):
        s = RE_QD_TORTO.sub("QD", s)
    s = RE_OC_TORTO.sub("OC ", s)
    s = RE_ROTULO_GRUDADO.sub(r" \1", s)
    s = RE_SIGLA_NUMERO.sub(r"\1 \2", s)
    return re.sub(r"\s+", " ", s).strip()


def _lixo(l) -> bool:
    """True se a linha é rótulo técnico/ID e não serve como nome ou descrição."""
    if not l or len(l.strip()) < 3:
        return True
    l = l.strip()
    return bool(RE_LIXO_NOME.match(l)) or bool(RE_ID_LONGO.match(l))


def _eh_mascara(l):
    """CPF/CNPJ mascarado (ex.: **.168.971/0001-** com ruído de OCR)."""
    return "*" in l and sum(c.isdigit() for c in l) >= 4 and len(l) < 30


# CPF/CNPJ que o OCR entregou torto (ex.: "00.394,460/0058-87" com vírgula no
# lugar do ponto): linha só de dígitos e pontuação, com cara de documento
RE_DOC_L = re.compile(r"^[\d\.\,\-/\s]{11,20}$")


def _eh_documento(l):
    l = l.strip()
    return bool(RE_DOC_L.match(l)) and sum(c.isdigit() for c in l) >= 11


RE_HORA_L = re.compile(r"^\d{1,2}\s?[h:]\s?\d{2}(?::\d{2})?$")


def _serve_de_nome(cand) -> bool:
    """A linha pode ser o nome de quem pagou ou recebeu?

    Três letras bastam: há recebedor com nome de três letras ("Ivo"), e a regra
    antiga de mais de 4 caracteres pulava o nome e pegava a linha de cima —
    no Pix do Inter lido por OCR, o horário ("10h00") ou o identificador da
    transação (um hash com um "€" do OCR no meio, que o RE_ID_LONGO não
    reconhece). Hash e horário continuam barrados aqui, e não no `_lixo`:
    ele também filtra descrição, e o centro de custo colado
    ("TB21QD51LT23C282M3") tem a mesma cara de hash."""
    cand = (cand or "").strip()
    if sum(ch.isalpha() for ch in cand) < 3 or RE_DIN_L.match(cand) or _lixo(cand):
        return False
    # "LTDA", "SPE", "S/A" sozinhos na linha são o FIM de um nome que quebrou
    # em duas (o recebedor longo do Pix impresso): o nome é a linha de cima.
    # Com três letras bastando, "LTDA" virava o recebedor, o `_limpar_empresa`
    # o apagava, e o arquivo saía "SEM DESCRICAO".
    if not _limpar_empresa(cand):
        return False
    # horário e data não são nome: quando o OCR perde o nome, a linha de cima
    # no Pix do Inter é a data ("Quinta, 01/01/2026")
    if RE_HORA_L.match(cand) or re.search(r"\d{2}/\d{2}/\d{4}", cand):
        return False
    return not (" " not in cand and len(cand) >= 16
                and sum(ch.isdigit() for ch in cand) >= len(cand) / 4)


def _nomes_antes_do_documento(nl):
    """No layout impresso os nomes vêm logo ANTES do CPF/CNPJ. Devolve-os na
    ordem em que aparecem, pulando rótulos técnicos."""
    nomes = []
    for i, l in enumerate(nl):
        if i == 0 or not (RE_CNPJ_L.search(l) or _eh_mascara(l) or _eh_documento(l)):
            continue
        for j in range(i - 1, -1, -1):
            cand = _sem_rotulo(nl[j])
            if RE_CNPJ_L.search(cand) or _eh_mascara(cand) or _eh_documento(cand):
                continue
            if _serve_de_nome(cand):
                if cand not in nomes:
                    nomes.append(cand)
                break
    return nomes


def _detectar_impresso(t):
    u = _sem_acento(t).upper()
    if "SICOOB" in u and ("INTERNET BANKING" in u or "SISBR" in u
                          or "TIPO PAGAMENTO" in u):
        if "PAGAMENTO DE BOLETO" in u:
            return ("SICOOB", "BOLETO")
        if "PAGAMENTO PIX" in u or "TIPO PAGAMENTO" in u:
            return ("SICOOB", "PIX")
        return ("SICOOB", "?")
    if "SOBRE A TRANSA" in u or "FALE COM A GENTE" in u or "BANCO INTER" in u:
        return ("INTER", "PGTO")
    return (None, None)


def _desc_pela_cara(nl):
    """A linha com cara de centro de custo / OC / NF (as regras fortes
    primeiro), para quando a descrição não vem colada no rótulo."""
    for regra in (RE_DESC_FORTE, RE_DESC_COLADO, RE_DESC_SITE):
        for l in nl:
            u = _sem_acento(l).upper()
            if regra.search(u) and not RE_ID_LONGO.match(l) and len(l) < 90 \
                    and "OUVIDORIA" not in u and "COMPROVANTE" not in u:
                return RE_ROTULO_DESC.sub("", l).strip() or None
    return None


#: Rótulo de descrição SOZINHO na linha ("Descrição:"): o OCR de uma imagem
#: lê a coluna dos rótulos inteira e só depois a dos valores, então o texto
#: da descrição fica longe do rótulo.
RE_ROTULO_DESC_SOLTO = re.compile(
    r'(?im)^\s*(?:Descri[çc][ãa]o|Observa[çc][ãa]o|Hist[óo]rico|Mensagem)'
    r'\s*:?\s*$')


RE_ENDERECO = re.compile(
    r'(?i)^\s*(?:RUA|R\.|AV\.?|AVENIDA|ALAMEDA|AL\.|RODOVIA|ROD\.|TRAVESSA|'
    r'PRA[ÇC]A|ESTRADA|ENDERE[ÇC]O)\b')


def _desc_em_colunas(t):
    """Imagem de banco desconhecido lida em colunas: o "Descrição:" fica
    solto e o texto dele, lá embaixo. Vale só a linha DEPOIS do rótulo, com
    centro de custo / OC / NF (a regra forte — "DISTRIBUI" é razão social de
    fornecedor) e que não seja endereço ("RUA X QD 5 LT 9")."""
    nl = [l.strip() for l in t.splitlines() if l.strip()]
    i = next((k for k, l in enumerate(nl) if RE_ROTULO_DESC_SOLTO.match(l)), None)
    if i is None:
        return None
    for l in nl[i + 1:]:
        u = _sem_acento(l).upper()
        if (RE_DESC_FORTE.search(u) or RE_DESC_COLADO.search(u)) \
                and not RE_ID_LONGO.match(l) and len(l) < 90 \
                and not RE_ENDERECO.match(u) and not l.endswith(":") \
                and "OUVIDORIA" not in u and "COMPROVANTE" not in u:
            return RE_ROTULO_DESC.sub("", l).strip() or None
    return None


def _campos_impresso(t):
    banco, tipo = _detectar_impresso(t)
    if not banco:
        return None
    nl = [l.strip() for l in t.splitlines() if l.strip()]

    # valor: último R$ não-zero em linha própria (boleto: é o "Pago";
    # Inter: é o "Valor total"; PIX: é o único)
    valores = [m.group(1) for l in nl for m in [RE_DIN_L.match(l)] if m]
    naozero = [v for v in valores
               if v.replace(".", "").replace(",", "").strip("0") != ""]
    valor = naozero[-1] if naozero else (valores[-1] if valores else None)

    # data: prioriza data com hora (o cabeçalho de impressão usa vírgula
    # e fica de fora); senão, data sozinha fora das 3 primeiras linhas
    datas = RE_DATA_HORA.findall(t)
    if not datas:
        for i, l in enumerate(nl):
            if i >= 3:
                m = RE_DATA_SO.match(l)
                if m:
                    datas.append(m.group(1))
    data = max(datas, key=lambda d: (datas.count(d), -datas.index(d))) if datas else None

    # descrição: primeiro a linha rotulada ("Descrição X"), que é a fonte
    # certa; só depois o palpite pela cara de centro de custo / OC / NF...
    desc = None
    for l in nl:
        if RE_ROTULO_DESC.match(l):
            cand = RE_ROTULO_DESC.sub("", l).strip()
            if cand and not _lixo(cand):
                desc = cand
                break
    if desc is None:
        desc = _desc_pela_cara(nl)
    if desc is None and banco == "SICOOB" and tipo == "PIX" and valor:
        # ...ou, no PIX, a linha logo depois do valor
        for i, l in enumerate(nl):
            if RE_DIN_L.match(l):
                if i + 1 < len(nl):
                    cand = nl[i + 1]
                    u = _sem_acento(cand).upper()
                    digitos = sum(c.isdigit() for c in cand) / max(len(cand), 1)
                    # o corte por proporção de dígitos existe para barrar
                    # código/hash, mas centro de custo também é cheio de
                    # número ("TB21QD51LT23C282M3", 58% dígitos) — por isso
                    # ele vale só quando não há cara de centro de custo
                    if not RE_ID_LONGO.match(cand) and len(cand) > 2 \
                            and not u.startswith("FINALIZADO") \
                            and not u.startswith("OUVIDORIA") \
                            and "{" not in cand and "}" not in cand \
                            and (digitos < 0.4 or RE_DESC_COLADO.search(u)):
                        desc = cand
                break

    pag = dest = None
    if banco == "SICOOB":
        if tipo == "BOLETO":
            # nomes: linha imediatamente anterior a cada CNPJ completo
            nomes = []
            for i, l in enumerate(nl):
                if RE_CNPJ_L.search(l):
                    for j in range(i - 1, -1, -1):
                        cand = _sem_rotulo(nl[j])
                        if not RE_CNPJ_L.search(cand) and len(cand) > 4 \
                                and not RE_DIN_L.match(cand) and not _lixo(cand):
                            if cand not in nomes:
                                nomes.append(cand)
                            break
            dest = nomes[0] if nomes else None           # beneficiário
            pag = nomes[1] if len(nomes) > 1 else None   # pagador
        else:  # PIX: nome vem na linha anterior ao CPF/CNPJ (mascarado)
            nomes = []
            for i, l in enumerate(nl):
                if (_eh_mascara(l) or RE_CNPJ_L.search(l)) and i > 0:
                    cand = _sem_rotulo(nl[i - 1])
                    if not _lixo(cand):
                        nomes.append(cand)
            pag = nomes[0] if nomes else None
            dest = nomes[1] if len(nomes) > 1 else None
    else:  # INTER novo
        nomes = _nomes_antes_do_documento(nl)
        # Quem manda na ordem dos nomes é a ordem dos RÓTULOS. O impresso de
        # 2026 traz "Quem pagou" antes de "Quem recebeu", e o Pix enviado de
        # hoje traz o contrário — e o OCR (psm 3) lê a coluna de rótulos
        # inteira antes da de valores, então o texto cai aqui e o aporte saía
        # invertido ("RECEBEDOR PARA PAGADOR"). Os rótulos o OCR preserva.
        def _rotulo(pat):
            return next((i for i, l in enumerate(nl) if re.match(pat, l, re.I)), None)
        i_pagou, i_recebeu = _rotulo(r"Quem\s+pagou\b"), _rotulo(r"Quem\s+recebeu\b")
        if i_pagou is not None and i_recebeu is not None and i_recebeu < i_pagou:
            nomes = nomes[1::-1] if len(nomes) > 1 else [None] + nomes
        pag = nomes[0] if nomes else None
        dest = nomes[1] if len(nomes) > 1 else None
        if dest is None:      # sem o 2º documento: último nome antes do rodapé
            for i, l in enumerate(nl):
                u = _sem_acento(l).upper()
                if u.startswith("FALE COM A GENTE") or u.startswith("CAPITAIS E REGI"):
                    for j in range(i - 1, -1, -1):
                        cand = _sem_rotulo(nl[j])
                        if len(cand) > 4 and not RE_DIN_L.match(cand) \
                                and not cand.isdigit() and not _lixo(cand) \
                                and cand != pag:
                            dest = cand
                            break
                    break
    return dict(banco=banco, tipo=tipo, valor=valor, data=data, desc=desc,
                pag=pag, dest=dest)


# --------------------------------------------------------------- OCR
_OCR = {"pronto": None, "lang": "por", "avisado": False, "relato": None,
        "erro_registrado": False}

#: Onde procurar o Tesseract fora do exe (rodando como script).
_CAMINHOS_TESSERACT_FIXOS = (Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),)

_log_ocr = util.log("separar_renomear.ocr")


def _diag_ocr(texto: str) -> None:
    """Uma linha no diagnostico.log. Existe para o teste poder ouvir."""
    _log_ocr.warning(texto)


def _erro_curto(e: Exception) -> str:
    return f"erro {type(e).__name__}: {e}"[:300]


def _configurar_ocr() -> bool:
    """Acha o Tesseract, liga o idioma e grava o RELATO no diagnostico.log.

    O relato existe por causa de 14/09/2026: noutro PC o Renomear devolvia
    "SEM VALOR - SEM DESCRICAO" e nada dizia se o Tesseract foi achado, se
    chegou a RODAR (antivírus e Smart App Control barram .exe sem assinatura
    na pasta temporária, onde o exe o descompacta) ou se faltava o idioma.
    `get_tesseract_version` e `get_languages` executam o binário de verdade,
    então o erro deles é o motivo que se procura."""
    relato = {"escolhido": "", "candidatos": [], "tessdata": "",
              "por_traineddata": False, "caminho_fora_do_ascii": False,
              "versao": "", "idiomas": []}
    _OCR["relato"] = relato
    try:
        import pytesseract
    except ImportError as e:
        relato["versao"] = _erro_curto(e)
        _diag_ocr(f"OCR: pytesseract não importou ({relato['versao']})")
        return False
    import shutil
    import sys
    cands = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        # Dois lugares, porque o codigo.zip roda em exes de duas gerações. A
        # partir do motor de 04/09/2026 o `tesseract.exe` mora na RAIZ do exe
        # (as DLLs dele já moravam lá: o PyInstaller as copiava para a raiz ao
        # analisar a pasta inteira, e a pasta `tesseract/` era uma segunda
        # cópia de 118 MB dos mesmos arquivos); nos exes anteriores continua
        # em `tesseract/`. Os idiomas ficam em `tessdata/` ao lado do exe.
        cands.append(Path(base) / "tesseract.exe")
        cands.append(Path(base) / "tesseract" / "tesseract.exe")
    cands.extend(_CAMINHOS_TESSERACT_FIXOS)
    achado = shutil.which("tesseract")
    if achado:
        cands.append(Path(achado))
    relato["candidatos"] = [(str(c), c.exists()) for c in cands]
    for c in cands:
        if c.exists():
            pytesseract.pytesseract.tesseract_cmd = str(c)
            relato["escolhido"] = str(c)
            tess = c.parent / "tessdata"
            relato["tessdata"] = str(tess) if tess.is_dir() else ""
            relato["por_traineddata"] = (tess / "por.traineddata").is_file()
            relato["caminho_fora_do_ascii"] = any(ord(ch) > 127 for ch in str(c))
            if tess.is_dir():
                os.environ["TESSDATA_PREFIX"] = str(tess)
            # uma thread por processo do Tesseract: quem paraleliza é o nosso
            # pool (_ocr_em_lote). Sem isso, cada chamada tenta usar todos os
            # núcleos e as chamadas simultâneas brigam entre si.
            os.environ.setdefault("OMP_THREAD_LIMIT", "1")
            try:
                relato["versao"] = str(pytesseract.get_tesseract_version())
            except Exception as e:                           # noqa: BLE001
                relato["versao"] = _erro_curto(e)            # vai no relato
            try:
                relato["idiomas"] = sorted(pytesseract.get_languages(config=""))
            except Exception as e:                           # noqa: BLE001
                relato["idiomas"] = [_erro_curto(e)]         # vai no relato
            _OCR["lang"] = "por" if "por" in relato["idiomas"] else "eng"
            _diag_ocr(f"OCR: tesseract={relato['escolhido']} "
                      f"versao={relato['versao']} idiomas={relato['idiomas']} "
                      f"tessdata={relato['tessdata'] or '(ausente)'} "
                      f"por.traineddata={'sim' if relato['por_traineddata'] else 'NÃO'} "
                      f"caminho_com_acento={'SIM' if relato['caminho_fora_do_ascii'] else 'não'}")
            return True
    _diag_ocr("OCR: nenhum Tesseract encontrado; procurado em "
              + "; ".join(f"{c} ({'existe' if e else 'não existe'})"
                          for c, e in relato["candidatos"]))
    return False


def _ocr_pagina(pagina, log=print, resolucao: int = 300) -> str:
    """OCR de UMA página sem camada de texto (comprovantes 'impressos').
    Para um PDF inteiro use _textos_das_paginas, que paraleliza."""
    if not _ocr_disponivel(log):
        return ""
    import pytesseract
    img = pagina.to_image(resolution=resolucao).original
    return pytesseract.image_to_string(img, lang=_OCR["lang"])


def _ocr_disponivel(log) -> bool:
    if _OCR["pronto"] is None:
        _OCR["pronto"] = _configurar_ocr()
    if not _OCR["pronto"] and not _OCR["avisado"]:
        log("[aviso] Comprovante sem texto e OCR indisponível — use o "
            "executável (já traz o OCR) ou instale o Tesseract OCR.")
        _OCR["avisado"] = True
    return bool(_OCR["pronto"])


def _n_workers_ocr() -> int:
    return min(8, max(2, os.cpu_count() or 4))


def _ocr_em_lote(pl, indices, log, resolucao=300, ao_concluir=None) -> dict:
    """OCR de várias páginas: renderiza em SÉRIE e reconhece em PARALELO.

    A renderização usa pypdfium2, que não é thread-safe, então fica na thread
    principal (é barata: ~0,1s por página). O Tesseract roda em subprocesso e
    solta o GIL, então o pool ganha de verdade — medido nos comprovantes
    reais: 0,96s por página em série contra 0,29s com 6 threads."""
    if not indices or not _ocr_disponivel(log):
        return {}
    import pytesseract
    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
    lang = _OCR["lang"]
    n = _n_workers_ocr()
    saida = {}

    def reconhecer(img):
        try:
            return pytesseract.image_to_string(img, lang=lang)
        except Exception as e:
            log(f"[ERRO] OCR: {e}")
            if not _OCR.get("erro_registrado"):
                # Só o primeiro: com o Tesseract barrado, TODA página falha
                # igual, e cem linhas iguais só empurram o relato para fora.
                _OCR["erro_registrado"] = True
                _diag_ocr(f"OCR: falhou ao reconhecer ({_erro_curto(e)}); "
                          f"relato={_OCR.get('relato')}")
            return ""

    def colher(futuros):
        for f in futuros:
            saida[pendentes.pop(f)] = f.result()
            if ao_concluir:
                ao_concluir()

    with ThreadPoolExecutor(max_workers=n) as ex:
        pendentes = {}
        for i in indices:
            # segura a produção: uma página a 300 dpi ocupa ~11 MB, não dá
            # para renderizar um PDF de 100 páginas todo de uma vez
            while len(pendentes) >= n * 2:
                prontos, _ = wait(pendentes, return_when=FIRST_COMPLETED)
                colher(prontos)
            try:
                img = pl.pages[i].to_image(resolution=resolucao).original
            except Exception as e:
                log(f"[ERRO] renderizar pág {i+1}: {e}")
                if ao_concluir:
                    ao_concluir()
                continue
            pendentes[ex.submit(reconhecer, img)] = i
        colher(list(pendentes))
    if saida and not any((t or "").strip() for t in saida.values()):
        log(f"[aviso] o OCR rodou em {len(saida)} página(s) e não leu texto "
            "nenhum — o motivo provável está no diagnostico.log (linhas \"OCR:\").")
    return saida


def _textos_das_paginas(pl, n, log=print, ao_concluir=None):
    """(texto, origem) de cada página — origem é '' | 'OCR' | 'OCR 400'.

    Páginas sem camada de texto vão para o OCR em lote a 300 dpi. As que
    ainda assim não produzirem descrição repetem a 400 dpi: em comprovante
    "impresso" (o texto virou curva vetorial) a resolução maior às vezes
    separa o centro de custo que a 300 dpi funde — e sem descrição o nome cai
    no de quem recebeu. Não usamos 400 dpi sempre porque é ~2x mais lento e,
    medido nos comprovantes reais, cada resolução acerta um conjunto
    diferente; como segunda tentativa, porém, só tem a ganhar."""
    saida = []
    faltam = []
    for i in range(n):
        try:
            t = pl.pages[i].extract_text() or ""
        except Exception as e:
            log(f"[ERRO] ler texto da pág {i+1}: {e}")
            t = ""
        saida.append((t, ""))
        if len(t.strip()) < 30:
            faltam.append(i)
        elif ao_concluir:
            ao_concluir()
    for i, t in _ocr_em_lote(pl, faltam, log, 300, ao_concluir).items():
        if t.strip():
            saida[i] = (t, "OCR")
    retentar = [i for i in faltam
                if saida[i][1] == "OCR" and not campos(saida[i][0]).get("desc")]
    for i, t in _ocr_em_lote(pl, retentar, log, 400).items():
        if t.strip() and campos(t).get("desc"):
            saida[i] = (t, "OCR 400")
    return saida

def _partes_nome(c, com_recebedor: bool = False):
    """Retorna (valor, 'miolo' inteligente do nome, data dd-mm).

    com_recebedor acrescenta quem recebeu ao miolo — serve para separar dois
    comprovantes de mesmo valor e mesma descrição (ex.: dois "ENGENHEIRO" de
    R$ 6.000,00 no mesmo dia, para pessoas diferentes)."""
    v = (c['valor'] or 'SEM VALOR').replace('.', '')
    dd = ''
    if c['data']:
        p = c['data'].split('/'); dd = p[0] + '-' + p[1]
    desc = _espacar_codigo(_corrigir_codigo_ocr(_sem_rotulo(c['desc']))) or None
    aporte = re.search(r'\b(APORTE|DISTRIBUI|TRANSF)', (desc or '').upper())
    dest = _limpar_empresa(c['dest'])
    pag = _limpar_empresa(c['pag'])
    # A DESCRIÇÃO manda, sempre que existe: é a regra do dono ("VALOR -
    # DESCRIÇÃO - DATA") e é dela que o casamento tira OC, NF e centro de
    # custo. A única troca é o aporte/transferência com os DOIS lados
    # conhecidos, que vira "PAGADOR PARA RECEBEDOR". Faltando um dos lados,
    # antes o miolo caía no recebedor e jogava a descrição fora: medido em
    # 13 Pix do Inter com "APORTE CAPITAL"/"TRANSF ENTRE CONTAS", que saíram
    # só com o nome de quem recebeu. O recebedor continua entrando quando é
    # ele que desempata dois nomes iguais (`com_recebedor`).
    if desc and aporte and pag and dest:
        meio = f"{pag} PARA {dest}"
    elif desc:
        meio = desc
    else:
        meio = dest or 'SEM DESCRICAO'
    meio = re.sub(r'\s+', ' ', (meio or '')).strip()
    if com_recebedor and dest and _sem_acento(dest).upper() not in _sem_acento(meio).upper():
        meio = f"{meio} - {dest}"
    return v, meio, dd

def nome_arquivo(c, modelo: str | None = None,
                 com_recebedor: bool = False) -> str:
    """Monta o nome do arquivo. modelo=None (ou igual ao padrão) usa o
    comportamento clássico; senão substitui as palavras-chave do modelo."""
    usar_padrao = not modelo or modelo.strip().upper() in ("", MODELO_PADRAO.upper())
    if com_recebedor and not usar_padrao and re.search(r'RECEBEDOR', modelo, re.I):
        com_recebedor = False          # o modelo já pede o recebedor
    v, meio, dd = _partes_nome(c, com_recebedor)
    if usar_padrao:
        # O corte dos 150 caracteres é na DESCRIÇÃO, nunca no fim: cortando o
        # fim, uma descrição longa (a do Pix aceita 140) levava junto o
        # " - dd-mm", e o casamento do Anexar perdia a data.
        folga = 150 - len(v) - 3 - ((len(dd) + 3) if dd else 0)
        if meio and len(meio) > folga:
            meio = meio[:max(folga, 0)].rstrip(" -")
        partes = [v] + ([meio] if meio else []) + ([dd] if dd else [])
        nome = ' - '.join(partes)
    else:
        nome = modelo
        for token, valor in (("DESCRIÇÃO", meio), ("DESCRICAO", meio),
                             ("RECEBEDOR", _limpar_empresa(c['dest']) or 'SEM RECEBEDOR'),
                             ("PAGADOR", _limpar_empresa(c['pag']) or 'SEM PAGADOR'),
                             ("VALOR", v),
                             ("DATA", dd or 'SEM DATA')):
            nome = nome.replace(token, valor)
        nome = re.sub(r'\s+', ' ', nome)
    nome = re.sub(r'[<>:"/\\|?*]', '', nome).strip()
    return nome[:150] or 'SEM DADOS'


# ------------------------------------------------------------ processamento
def _destino_unico(pasta: Path, base: str) -> Path:
    alvo = pasta / f"{base}.pdf"; n = 2
    while alvo.exists():
        alvo = pasta / f"{base} ({n}).pdf"; n += 1
    return alvo

#: Comprovante em IMAGEM: vários bancos (e o print do celular) só dão isso.
IMAGENS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif",
           ".jfif"}

#: EXIF "Orientation" -> como desvirar. Foto de celular vem deitada com a
#: marca dizendo "gire 90°", e o OCR de uma página deitada não lê nada.
#: À mão, e não `ImageOps.exif_transpose`: o exe só leva os módulos do PIL
#: que alguém importa, e `PIL.ImageOps` ninguém importa (a mesma família do
#: `tkinter.font` da v1.0.71 — ver a regra de ouro no CLAUDE.md).
_DESVIRAR = {2: ("FLIP_LEFT_RIGHT",), 3: ("ROTATE_180",),
             4: ("FLIP_TOP_BOTTOM",), 5: ("FLIP_LEFT_RIGHT", "ROTATE_90"),
             6: ("ROTATE_270",), 7: ("FLIP_LEFT_RIGHT", "ROTATE_270"),
             8: ("ROTATE_90",)}


def imagem_para_pdf(origem: Path, destino: Path) -> None:
    """Uma imagem vira um PDF de uma página, em pé e em RGB.

    300 dpi de propósito: o OCR renderiza a página a 300 (e tenta 400), e
    assim cada pixel da foto vira um pixel da renderização — nem perde
    detalhe de foto boa, nem estica print pequeno."""
    from PIL import Image
    with Image.open(origem) as img:
        quadros = getattr(img, "n_frames", 1) or 1
        # TIFF do scanner com vários comprovantes: uma página do PDF por
        # quadro, e a separação de página já faz o resto. GIF animado não é
        # comprovante: dele, só o 1º quadro.
        if img.format != "TIFF":
            quadros = 1
        paginas = []
        for q in range(quadros):
            img.seek(q)
            paginas.append(_em_pe_e_rgb(img, Image))
        paginas[0].save(destino, "PDF", resolution=300.0, save_all=True,
                        append_images=paginas[1:])


def _em_pe_e_rgb(img, Image):
    try:
        orientacao = img.getexif().get(0x0112, 1)
    except Exception:
        orientacao = 1
    saida = img
    for passo in _DESVIRAR.get(orientacao, ()):
        saida = saida.transpose(getattr(Image.Transpose, passo))
    if saida.mode != "RGB":
        fundo = Image.new("RGB", saida.size, (255, 255, 255))
        if saida.mode in ("RGBA", "LA", "P"):
            saida = saida.convert("RGBA")
            fundo.paste(saida, mask=saida.split()[-1])
        else:
            fundo.paste(saida.convert("RGB"))
        saida = fundo
    return saida.copy() if saida is img else saida


def _imagens_como_pdf(pasta_entrada: Path, pasta_saida: Path, temp: Path,
                      log) -> list[Path]:
    """As imagens da pasta de entrada, já convertidas (na pasta temporária,
    com o MESMO nome e .pdf). Imagem que não abre vira erro no registro e
    fica de fora — nunca derruba o lote."""
    convertidas = []
    for img in sorted(pasta_entrada.iterdir()):
        if (img.suffix.lower() not in IMAGENS or not img.is_file()
                or pasta_saida in img.parents):
            continue
        # "foto.jpg.pdf": o registro ("[OCR] foto.jpg.pdf pág 1") mostra o
        # arquivo que a pessoa tem na pasta, e jpg/png de mesmo nome não colidem.
        alvo = temp / f"{img.name}.pdf"
        try:
            imagem_para_pdf(img, alvo)
        except Exception as e:
            log(f"[ERRO] ler a imagem {img.name}: {e}")
            continue
        convertidas.append(alvo)
    return convertidas


def _contar_paginas(pdfs, log) -> int:
    """Total de páginas, para a barra de progresso saber onde é o fim.
    Só lê o índice do PDF (rápido), não o conteúdo."""
    # import tardio: só quem separa paga o pypdf
    from pypdf import PdfReader
    total = 0
    for p in pdfs:
        try:
            total += len(PdfReader(str(p)).pages)
        except Exception:
            pass                    # o erro real aparece ao processar
    return total


def _nomes_finais(lista_campos, modelo=None, ja_existe=None) -> list[str]:
    """Nome de cada comprovante, decidido olhando o lote INTEIRO.

    Quando dois comprovantes caem no mesmo nome (mesmo valor, mesma descrição,
    mesmo dia), TODOS eles ganham o nome de quem recebeu — não só o segundo.
    Deixar um sem o nome não ajudaria nem quem lê a pasta nem o casamento
    automático, que precisa distinguir os dois para não anexar trocado."""
    from collections import Counter
    bases = [nome_arquivo(c, modelo) for c in lista_campos]
    quantos = Counter(bases)
    finais = []
    for c, base in zip(lista_campos, bases):
        repete = quantos[base] > 1 or (ja_existe(base) if ja_existe else False)
        finais.append(nome_arquivo(c, modelo, com_recebedor=True)
                      if repete else base)
    return finais


def processar(pasta_entrada, pasta_saida, log=print, modelo: str | None = None,
              progresso=None, parar=None):
    """Separa e renomeia. `parar` é uma função que responde "pare agora?".

    Sem ela, a única maneira de interromper era matar a thread — e matar no
    meio da 2ª passada, a que GRAVA, deixa PDF pela metade na pasta de saída e
    nenhum registro do que aconteceu. Com ela, a parada acontece entre um
    arquivo e outro (1ª passada) ou entre uma página e outra (2ª), que são os
    dois instantes em que nada está pela metade.

    Parar durante a LEITURA não grava nada: os nomes só podem ser decididos
    com o lote inteiro na mão (ver `_nomes_finais`), e gravar meio lote daria
    nomes diferentes dos que sairiam ao rodar tudo de novo."""
    # import tardio: só quem separa paga o pdfplumber e o pypdf
    import pdfplumber
    from pypdf import PdfReader, PdfWriter
    parou = parar or (lambda: False)
    pasta_entrada = Path(pasta_entrada); pasta_saida = Path(pasta_saida)
    pasta_saida.mkdir(parents=True, exist_ok=True)
    pdfs = [p for p in sorted(pasta_entrada.glob("*.pdf"))
            if pasta_saida not in p.parents and p.parent != pasta_saida]
    # Imagens (jpg, png...) entram como PDF de uma página, numa pasta
    # temporária: daí em diante seguem o caminho de qualquer PDF sem texto
    # (o OCR), e o renomeado sai em PDF, que é o que o Anexar procura.
    import shutil
    import tempfile
    temp = Path(tempfile.mkdtemp(prefix="renomear_imagens_"))
    try:
        imagens = _imagens_como_pdf(pasta_entrada, pasta_saida, temp, log)
        return _processar(pdfs + imagens, len(imagens), pasta_saida, log,
                          modelo, progresso, parou, pdfplumber, PdfReader,
                          PdfWriter)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def _processar(pdfs, n_imagens, pasta_saida, log, modelo, progresso, parou,
               pdfplumber, PdfReader, PdfWriter):
    total_paginas = 0; erros = 0; sem_descricao = []; paginas_lidas = 0
    total_esperado = _contar_paginas(pdfs, log)
    log(f"{len(pdfs) - n_imagens} arquivo(s) PDF"
        + (f" e {n_imagens} imagem(ns)" if n_imagens else "")
        + f" na pasta de entrada, {total_esperado} página(s).")
    if progresso:
        progresso(0, total_esperado)

    # ---- 1ª passada: lê tudo. É aqui que mora o OCR (em lote, paralelo) e
    # é aqui que o tempo passa. Guarda só os campos — texto não fica retido.
    itens = []                                    # (pdf_path, pág, campos)
    for pdf_path in pdfs:
        # Entre arquivos: é a granularidade que dá para ter sem interromper um
        # lote de OCR já em voo (o pool interno de `_textos_das_paginas` lê o
        # arquivo inteiro antes de devolver).
        if parou():
            log("\n⏹ Interrompido durante a leitura — nada foi gravado.")
            return 0, erros
        try:
            pl = pdfplumber.open(str(pdf_path))   # abre UMA vez por arquivo
        except Exception as e:
            log(f"[ERRO] abrir {pdf_path.name}: {e}"); erros += 1; continue
        with pl:
            def _uma_lida():
                nonlocal paginas_lidas
                paginas_lidas += 1
                if progresso:
                    progresso(paginas_lidas, total_esperado)

            n = len(pl.pages)
            for i, (txt, via) in enumerate(_textos_das_paginas(pl, n, log,
                                                               _uma_lida)):
                if via:
                    log(f"  [{via}] {pdf_path.name} pág {i+1}")
                itens.append((pdf_path, i, campos(txt)))

    if parou():
        log("\n⏹ Interrompido antes de gravar — nada foi gravado.")
        return 0, erros

    # ---- os nomes só podem ser decididos com o lote todo na mão: é o que
    # permite dar o nome de quem recebeu aos DOIS de um valor repetido
    finais = _nomes_finais([c for _, _, c in itens], modelo,
                           lambda b: (pasta_saida / f"{b}.pdf").exists())

    # ---- 2ª passada: grava (rápido). Reabre cada PDF uma vez só.
    por_arquivo = {}
    for (pdf_path, i, c), base in zip(itens, finais):
        por_arquivo.setdefault(pdf_path, []).append((i, c, base))
    interrompido = False
    for pdf_path, paginas in por_arquivo.items():
        if parou():
            interrompido = True
            break
        try:
            reader = PdfReader(str(pdf_path))
        except Exception as e:
            log(f"[ERRO] abrir {pdf_path.name}: {e}")
            erros += len(paginas); continue
        for i, c, base in paginas:
            # ENTRE páginas, nunca no meio de uma: gravar um PDF de uma página
            # leva milissegundos, então quem pediu para parar espera pouco e a
            # pasta de saída nunca fica com arquivo pela metade.
            if parou():
                interrompido = True
                break
            try:
                w = PdfWriter(); w.add_page(reader.pages[i])
                destino = _destino_unico(pasta_saida, base)
                with open(destino, 'wb') as fh:
                    w.write(fh)
                total_paginas += 1
                if not c.get('desc'):
                    sem_descricao.append(destino.name)
            except Exception as e:
                log(f"[ERRO] {pdf_path.name} pág {i+1}: {e}"); erros += 1
    log(f"\n{'⏹ Interrompido' if interrompido else 'Concluído'}: "
        f"{total_paginas} comprovante(s) gerado(s) em "
        f"{str(pasta_saida).replace(chr(92), '/')}"
        + (f" | {erros} erro(s)" if erros else "")
        + (" — o resto não foi gravado; rode de novo para completar."
           if interrompido else ""))
    if sem_descricao:
        # sem descrição o nome cai em quem recebeu, e o casamento automático
        # perde OC/NF e centro de custo — vale a pena o usuário saber quais são
        log(f"\n{len(sem_descricao)} comprovante(s) sem descrição no banco — "
            f"o nome usou quem recebeu. Confira se precisa ajustar à mão:")
        for n in sem_descricao[:20]:
            log(f"   • {n}")
        if len(sem_descricao) > 20:
            log(f"   ... e mais {len(sem_descricao) - 20}")
    return total_paginas, erros


# ------------------------------------------------------------ GUI
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import widgets


class SepararFrame(ttk.Frame):
    """Conteúdo do app Separar e Renomear (usável sozinho ou como aba)."""

    def __init__(self, master):
        super().__init__(master)
        self.ent, self.sai = tk.StringVar(), tk.StringVar()
        self.v_tipo_nome = tk.StringVar(value="padrao")
        self.v_modelo = tk.StringVar(value=MODELO_PADRAO)
        self.fila = queue.Queue()
        # A thread do processamento, o pedido de parada e o que a barra
        # lateral mostra. Antes a thread era anônima: ninguém de fora sabia
        # que ela existia, então a barra não acendia nada num OCR de 107
        # páginas e sair do app a matava no meio da gravação.
        self._thread = None
        self._parar = threading.Event()
        self._tarefa_atual = ""
        # Último motivo de falha do `_drain`, para não repetir a mesma linha a
        # cada 150 ms (ver o `except` de lá).
        self._erro_drain = None
        #: A linha de fecho do último lote (ver `_drenar`).
        self._resumo = ""
        self._montar()
        try:                             # já nasce na cor do tema (sem flash)
            self.aplicar_cores(util.cor_escura(ttk.Style().lookup("TFrame", "background")))
        except Exception:
            pass
        self.after(150, self._drain)

    def _montar(self):
        PADX = widgets.PADX

        # ---- cabeçalho
        cab = widgets.Cabecalho(
            self, "Separar e Renomear",
            "Separa cada página em um comprovante e renomeia lendo o conteúdo.",
            trilha="Comprovantes  ›  Separar e Renomear")
        cab.pack(fill="x", padx=PADX, pady=(16, 12))
        # O meio da tela rola quando não cabe (ver `widgets.AreaRolavel`).
        corpo = widgets.AreaRolavel(self)
        # Ação única: o verde é o único botão do cabeçalho.
        self.btn = widgets.Botao(cab.acoes, "Separar e Renomear", papel="acao",
                                 command=self._executar)
        self.btn.pack(side="left")

        # ---- card: pastas de trabalho
        pastas = widgets.Cartao(corpo, "Pastas de trabalho", 1)
        pastas.pack(fill="x", padx=PADX, pady=(0, 12))
        ttk.Label(pastas, text="ENTRADA — PDFs OU IMAGENS ORIGINAIS", style="Rotulo.TLabel"
                  ).grid(row=0, column=0, sticky="w", pady=(0, 3))
        ttk.Entry(pastas, textvariable=self.ent
                  ).grid(row=1, column=0, sticky="we", padx=(0, 8), pady=(0, 12))
        widgets.Botao(pastas, "Selecionar…", papel="neutro",
                      command=lambda: self.ent.set(
                          (filedialog.askdirectory() or self.ent.get())
                          .replace("\\", "/"))
                      ).grid(row=1, column=1, sticky="w", pady=(0, 12))
        ttk.Label(pastas, text="SAÍDA — RENOMEADOS (SUGERIDA AUTOMATICAMENTE)",
                  style="Rotulo.TLabel").grid(row=2, column=0, sticky="w",
                                              pady=(0, 3))
        ttk.Entry(pastas, textvariable=self.sai
                  ).grid(row=3, column=0, sticky="we", padx=(0, 8))
        widgets.Botao(pastas, "Selecionar…", papel="neutro",
                      command=lambda: self.sai.set(
                          (filedialog.askdirectory() or self.sai.get())
                          .replace("\\", "/"))).grid(row=3, column=1, sticky="w")
        pastas.columnconfigure(0, weight=1)
        self.ent.trace_add("write", self._sugerir_saida)

        # ---- card: nome dos arquivos
        nome = widgets.Cartao(corpo, "Nome dos arquivos", 2)
        nome.pack(fill="x", padx=PADX, pady=(0, 12))
        ttk.Radiobutton(nome, text=f"Padrão:  {MODELO_PADRAO}",
                        variable=self.v_tipo_nome, value="padrao"
                        ).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Radiobutton(nome, text="Personalizado:",
                        variable=self.v_tipo_nome, value="custom"
                        ).grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(nome, textvariable=self.v_modelo, width=48
                  ).grid(row=1, column=1, sticky="we", padx=(8, 0), pady=(6, 0))
        self.lbl_dica = ttk.Label(
            nome, style="Apoio.TLabel", justify="left", wraplength=760,
            text="Use VALOR, DESCRIÇÃO, DATA, PAGADOR e RECEBEDOR na ordem que "
                 "quiser (ex.: DATA - VALOR - RECEBEDOR). Inclua sempre o VALOR: "
                 "é ele que permite o casamento automático na hora de anexar.")
        self.lbl_dica.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 2))
        # O exemplo é monoespaçado de propósito: ele mostra um NOME DE ARQUIVO,
        # e é a mesma fonte em que o nome vai aparecer no registro abaixo.
        self.lbl_ex = ttk.Label(
            nome, style="Apoio.TLabel", font=widgets.FONTE_MONO,
            text="ex.:  70,00 - RPB 24 QD 26A LT 12 OC 5979 - 20-07.pdf")
        self.lbl_ex.grid(row=3, column=0, columnspan=2, sticky="w")
        nome.columnconfigure(1, weight=1)

        # ---- barra de execução, acima do registro
        acao = ttk.Frame(self, style="Fundo.TFrame")
        acao.pack(fill="x", padx=PADX, pady=(0, 10))
        self.barra_exec = widgets.BarraExecucao(acao)
        self.barra_exec.pack(fill="x")
        self.lbl_status = self.barra_exec.lbl
        self.barra = self.barra_exec.pb

        # ---- card: registro (cresce quando tem o que mostrar)
        self.reg = widgets.Cartao(self, "Registro", padding=(12, 10))
        self.reg.pack(fill="x", padx=PADX, pady=(0, 12))
        self.txt = tk.Text(self.reg, wrap="word", relief="flat",
                           borderwidth=0, highlightthickness=0)
        self.txt.pack(fill="both", expand=True)
        widgets.estilo_log(self.txt)
        self._mostrar_placeholder()
        widgets.registro_elastico(self.reg, self.txt)
        corpo.encaixar(acao, self.reg)

    def aplicar_cores(self, escuro: bool):
        """Cor do registro. As legendas seguem o tema pelo estilo nomeado."""
        try:
            widgets.estilo_log(self.txt, escuro)
        except tk.TclError:
            pass

    def _mostrar_placeholder(self):
        """Estado inicial do Registro — evita a área vazia parecer 'quebrada'."""
        self.txt.delete("1.0", "end")
        self.txt.insert("end", "\n\n", "ph")
        self.txt.insert("end", "Os comprovantes renomeados aparecerão aqui.\n", "ph")
        self.txt.insert("end", "\nEscolha as pastas acima e clique em "
                               "“Separar e Renomear”.\n", "ph")
        self.txt.insert("end", "Comprovantes sem texto passam por OCR "
                               "automaticamente.\n", "ph")

    def _sugerir_saida(self, *_):
        if self.ent.get() and not self.sai.get():
            self.sai.set(str(Path(self.ent.get()) / "RENOMEADOS").replace("\\", "/"))

    def _log(self, m):
        self.fila.put(("log", m))

    def _drain(self):
        try:
            while True:
                kind, m = self.fila.get_nowait()
                if kind == "log":
                    self.txt.insert("end", m + "\n"); self.txt.see("end")
                    # A linha de fecho do lote é a que o Início mostra como
                    # "resultado". Guardada aqui porque o worker roda noutra
                    # thread, e quem escreve no `atividade.jsonl` é sempre a
                    # thread da interface.
                    if m.lstrip().startswith(("Concluído:", "⏹ Interrompido")):
                        self._resumo = " ".join(m.split())
                elif kind == "prog":
                    feitas, total = m
                    if total:            # dá para mostrar quanto falta
                        self.barra_exec.progresso(feitas, total)
                        self.lbl_status.config(text="Processando as páginas…")
                else:
                    estado, fatal = m or ("ok", "")
                    self.barra_exec.terminou(
                        {"erro": "Terminou com erro — veja o Registro.",
                         "atencao": "Concluído com avisos — veja o Registro."}
                        .get(estado, "Concluído."))
                    self.btn.config(state="normal")
                    widgets.registrar_atividade(
                        "sep", "Separar e Renomear", estado,
                        str(fatal or self._resumo or "concluído")[:120])
        except queue.Empty:
            pass
        except Exception as e:                              # noqa: BLE001
            # A bomba de UI NUNCA pode morrer, e por isso o reagendamento está
            # no `finally`. Um `tk.TclError` aqui (mexer num widget recém
            # destruído, por exemplo) parava o ciclo para sempre: o registro
            # congelava, o botão nunca voltava e o OCR seguia rodando — sem
            # ninguém saber sequer se dava para fechar o app. É o modelo do
            # `_drain` do Anexar.
            #
            # O motivo vai para o próprio Registro, e não para o
            # `diagnostico.log`: esta aba não importa o `config` do Anexar, e
            # criar essa dependência só para registrar uma linha custaria mais
            # do que resolve. Só quando MUDA — repetido a cada 150 ms, ele
            # afogaria o que a pessoa precisa ler.
            motivo = repr(e)
            if motivo != self._erro_drain:
                self._erro_drain = motivo
                self.fila.put(("log", f"[!] falha ao atualizar a tela: {motivo}"))
        finally:
            self.after(150, self._drain)

    def _executar(self):
        if self._thread is not None and self._thread.is_alive():
            return                       # já está rodando: o clique não enfileira
        if not self.ent.get() or not Path(self.ent.get()).exists():
            messagebox.showerror("Erro", "Selecione a pasta de entrada."); return
        if not self.sai.get():
            self.sai.set(str(Path(self.ent.get()) / "RENOMEADOS").replace("\\", "/"))
        # TUDO que vem do formulário é lido AQUI, na thread da interface, e vai
        # por argumento. O `modelo` já era; as duas pastas eram lidas de dentro
        # da thread, e ler `StringVar` fora da thread da janela é falar com o
        # Tcl de outro lugar — trava ou erra sem hora marcada, que é a falha
        # que nunca aparece em teste.
        entrada = self.ent.get()
        saida = self.sai.get()
        modelo = None if self.v_tipo_nome.get() == "padrao" else self.v_modelo.get()
        self._parar.clear()
        self.btn.config(state="disabled")
        self._resumo = ""
        self.barra_exec.comecou("Processando…")
        self.barra.start(12)
        self._tarefa_atual = "Separar e Renomear"
        self.txt.delete("1.0", "end")

        def work():
            import time as _t
            inicio = _t.time()
            self._log(f"⏱ Início: {_t.strftime('%H:%M:%S')}")
            estado, fatal = "ok", ""
            try:
                gerados, erros = processar(
                    entrada, saida, self._log, modelo,
                    progresso=lambda f, t: self.fila.put(("prog", (f, t))),
                    parar=self._parar.is_set)
                if erros:
                    estado = "atencao" if gerados else "erro"
                elif self._parar.is_set():
                    estado = "atencao"
            except Exception as ex:
                self._log("ERRO FATAL: " + str(ex))
                estado, fatal = "erro", f"parou por erro: {ex}"
            self._log(f"⏱ Fim: {_t.strftime('%H:%M:%S')} — tempo total: "
                      f"{_fmt_dur(_t.time() - inicio)}")
            self.fila.put(("fim", (estado, fatal)))
        self._thread = threading.Thread(target=work, daemon=True,
                                        name="separar-renomear")
        self._thread.start()

    def ocupado(self) -> str | None:
        """O que esta aba está fazendo agora, ou None.

        A barra lateral pergunta isto no pulso dela para acender o ● na aba que
        trabalha. Aqui não há navegador — o trabalho é OCR e disco —, mas um
        arquivo de 107 páginas leva minutos, e sem responder nada a aba parecia
        parada. Mesma forma de `ExtratosSicoobFrame.ocupado`: uma frase ou
        None, nunca um booleano, porque o rodapé escreve a tarefa."""
        t = self._thread
        if t is not None and t.is_alive():
            return self._tarefa_atual or "Separar e Renomear"
        return None

    def fechar(self):
        """Pede parada e espera um pouco (chamar ao sair do app).

        Seguro de chamar SEMPRE, inclusive sem nada rodando.

        A thread continua `daemon=True` de propósito, e isso é uma ESCOLHA
        entre dois modos de falhar. Sem daemon, um OCR longo seguraria o
        processo depois de a janela sumir — exatamente o defeito que a aba
        Acessórias corrige logo ali. Com daemon e sem mais nada, o
        interpretador matava a thread no meio da 2ª passada, a que grava, e
        sobrava PDF pela metade na pasta de saída. A saída é a terceira: pedir
        parada (o `processar` conclui a página em curso — milissegundos) e
        esperar um pouco por ela. Passado o prazo, o daemon garante que o app
        fecha assim mesmo; o que se perde é trabalho ainda não gravado, e não
        um arquivo corrompido.

        Também não trocamos a thread por um `ThreadPoolExecutor`: aqui não há
        navegador nem sessão única a proteger (a regra "Playwright sync = uma
        única thread" não alcança esta aba), e as threads do executor NÃO são
        daemon — adotá-lo traria de volta o processo invisível que o daemon
        evita."""
        self._parar.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=5)


def main():
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)   # texto nítido em telas HiDPI
    except Exception:
        pass
    root = tk.Tk(); root.title("Separar e Renomear Comprovantes")
    try:
        root.state("zoomed")          # ocupa a tela inteira (Windows)
    except tk.TclError:
        root.geometry("900x620")
    try:
        import sv_ttk                 # tema moderno (visual Windows 11)
        sv_ttk.set_theme("light")
    except Exception:
        pass
    SepararFrame(root).pack(fill="both", expand=True)
    root.mainloop()


if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 3:
        processar(sys.argv[1], sys.argv[2],
                  modelo=(sys.argv[3] if len(sys.argv) > 3 else None))
    else:
        main()
