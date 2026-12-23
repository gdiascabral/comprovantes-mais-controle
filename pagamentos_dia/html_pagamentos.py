# -*- coding: utf-8 -*-
"""
HTML dos pagamentos do dia — **PROVISÓRIO**, até a remessa CNAB virar o
caminho do dia (pedido do dono em 11/09/2026).

Até aqui estes dois HTMLs eram gerados FORA do app, por um script solto que
relia o `.xlsx` do passo 2 e um JSON tirado do ERP à parte. Agora saem do
botão "Gerar HTML dos pagamentos" da aba Remessa/Retorno, do que a aba já tem
em memória — sem login e sem chamada nova ao ERP:

- **geral** (`pagamentos_<período>.html`): todas as contas do passo 2 num
  HTML só, com "Copiar" no dado de pagamento, no valor e na descrição, e a
  caixa "já paguei" que risca a linha. Sai do `self.resultado`
  (`relatorio.Resultado.contas`) — as MESMAS linhas das abas por conta da
  planilha;
- **pessoa física** (`pagamentos_pessoa_fisica_lancamento_<período>.html`):
  a conta/centro de custo PESSOA FISICA - APENAS LANÇAMENTO ("PF" para o
  dono — não é separação por CPF/CNPJ), com "Gerar PDF" no layout do
  "Relatório de Pagamentos por Vencimento" do Mais Controle. Sai da lista do
  passo 1 (`self.lancamentos`): a aba NÃO ENTRARAM não traz vencimento,
  categoria, nº do documento nem centro de custo, e a lista traz. Vem de lá
  também porque essa conta nasce DESMARCADA no passo 2 (é conta de ajuste) —
  tirar dela o HTML obrigaria a marcá-la só para isso.

Módulo puro: sem tkinter, sem rede, sem navegador. Quem chama é o
`pagamentos_frame._gerar_html_pagamentos`, na thread da interface — é disco
local e leva milissegundos.

**Como remover** quando a remessa assumir: apagar este arquivo, o
`modelos_html.py` e `tests/test_html_pagamentos.py`; no `pagamentos_frame.py`,
apagar o método `_gerar_html_pagamentos` e as linhas marcadas
"HTML provisório" (o import, o botão `b_html` e as duas que o acendem e
apagam); e o parágrafo do CLAUDE.md na entrada do `pagamentos_frame.py`.
"""
from __future__ import annotations

import base64
import json
import re
import unicodedata
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import NamedTuple

from . import modelos_html
from . import nivel
from . import ocr_boleto
from . import pix_contas
from . import regras_pagamento as regras
from . import relatorio

#: O nome da conta como o ERP escreve. A comparação é por `e_conta_pf`, sem
#: acento, caixa, espaço nem pontuação — o nome é digitado por gente.
CONTA_PF = "PESSOA FISICA - APENAS LANÇAMENTO"
_CHAVE_PF = "pessoafisicaapenaslancamento"

#: O logotipo do cabeçalho do PDF de pessoa física, procurado ao lado da
#: planilha e depois na pasta do app. O primeiro é o nome "oficial"; o
#: segundo é o que o script de fora já usava, e que a pasta do dono já tem.
NOMES_LOGO = ("logo_relatorio_pf.png", "logo_mais_controle.png")
#: O rodapé do PDF: uma linha por linha do arquivo (a 1ª sai em negrito).
#: Mora fora do repositório porque é nome, endereço e e-mail da empresa.
NOME_RODAPE = "rodape_relatorio_pf.txt"
_LOGO_MAX = 2_000_000
_RODAPE_MAX_LINHAS = 4

#: Prefixo do link de um lançamento (parcela) no Mais Controle. É cópia de
#: `anexar.config.MC_URL_LANCAMENTO` (o que `anexar/mc_api.py` usa para abrir
#: um lançamento): este módulo é puro e não importa o `anexar`, que puxa
#: `util`. Um teste confere que as duas continuam iguais.
URL_LANCAMENTO = "https://acessar.maiscontroleerp.com.br/#/payable-installments/"

SUBTITULO_GERAL = "vencimentos em aberto no Mais Controle - todas as contas"

#: Até quantos caracteres a descrição do HTML geral vai para o campo de
#: descrição do banco. O Inter aceita bem mais (dono, 14/09/2026), e só a
#: conta que diz INTER no nome leva 140. Todas as outras levam 100: no Sicoob
#: o campo deixou digitar 140, mas "vira e mexe ele limita", e um limite que
#: muda sem aviso é descoberto na hora de colar. O lado seguro é o curto —
#: com a regra ao contrário ("SICOOB no nome → 100"), a conta Sicoob cujo
#: nome não dissesse SICOOB levava 140, e o banco podia cortar justamente a
#: NF e a OC do fim. Quem aplica é `descricao_para_colar`, sem cortar NF nem OC.
LIMITE_DESCRICAO_INTER = 140
LIMITE_DESCRICAO = 100

_CENTAVO = Decimal("0.01")
_PLACEHOLDER = re.compile(r"__([A-Z][A-Z_]*[A-Z])__")


# --------------------------------------------------------------------------
# Texto e dinheiro
# --------------------------------------------------------------------------
def e_conta_pf(nome) -> bool:
    """A conta é a PESSOA FISICA - APENAS LANÇAMENTO?"""
    return re.sub(r"[^a-z0-9]", "", relatorio.chave(nome or "")) == _CHAVE_PF


def escapar(texto) -> str:
    """Texto para dentro do HTML. Escrito à mão (cinco trocas) para não
    trazer módulo novo para o exe — ver a regra de ouro do CLAUDE.md."""
    s = "" if texto is None else str(texto)
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def json_para_script(dado) -> str:
    """JSON que pode ir dentro de `<script>` sem fechá-lo.

    `<`, `>` e `&` viram escape unicode: um favorecido escrito
    `</script><script>…` deixa de ser tag e continua sendo o mesmo texto
    quando o navegador lê o JSON."""
    return (json.dumps(dado, ensure_ascii=False)
            .replace("&", "\\u0026").replace("<", "\\u003c")
            .replace(">", "\\u003e").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))


def dinheiro(valor) -> Decimal:
    """O valor em Decimal, com duas casas. O ERP manda float; a soma é aqui."""
    try:
        d = valor if isinstance(valor, Decimal) else Decimal(
            str(valor if valor not in (None, "") else 0))
        return d.quantize(_CENTAVO, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


def centavos(valor) -> int:
    """O que viaja para o navegador: inteiro, que soma sem perder centavo."""
    return int(dinheiro(valor) * 100)


def valor_para_colar(valor) -> str:
    """`1234,56` — sem milhar, que é como o campo de valor do banco aceita."""
    return f"{dinheiro(valor):.2f}".replace(".", ",")


def reais(valor) -> str:
    """`R$ 1.234,56`, pelo formatador de sempre da aba."""
    return relatorio.brl(dinheiro(valor))


def para_colar(texto) -> str:
    """Descrição e favorecido como o campo de descrição do banco aceita: sem
    acento e só letra, número, espaço e `. , / -` — o mesmo corte que o
    script de fora fazia."""
    s = relatorio.sem_acento(texto or "").replace("\n", " ")
    s = re.sub(r"[^A-Za-z0-9 .,/\-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


#: Quem recebe o reembolso não é informação para o extrato do banco (dono,
#: 14/09/2026). "(Reembolso Fulano)" sai inteiro; fora de parênteses sai a
#: palavra "reembolso" e as palavras só de letras depois dela — o nome —, até
#: uma parada e no máximo `_MAX_PALAVRAS_DE_QUEM`. Tirar "até o próximo
#: separador" apagava o que vinha depois ("Reembolso material QD 98 LT 97
#: casa 2" perdia o lote); o teto de três deixava o fim de um nome comprido
#: ("Reembolso Fulana Sicrana de Tal" sobrava "Tal").
_REEMBOLSO_ENTRE_PARENTESES = re.compile(r"\([^()]*reembols[^()]*\)", re.I)
_MAX_PALAVRAS_DE_QUEM = 5
#: As PARADAS do filtro do reembolso, numa lista só: palavras que abrem centro
#: de custo ou imóvel (o que vem depois é o lote) e rótulos de documento (o
#: que vem depois é o número, e o rótulo "NF"/"OC" é o que o Anexar lê — sem
#: ele, "Reembolso NF 1234 material" virava "1234 material").
PARADAS_DO_REEMBOLSO = frozenset({
    "QD", "LT", "TB", "RR", "RPB", "CASA", "CS", "LOTE", "QUADRA",
    "NF", "NFE", "NFS", "OC", "OS"})
_PEDACOS = re.compile(r"[A-Za-z0-9]+|\s+|[^A-Za-z0-9\s]")
_SO_LETRAS = re.compile(r"[A-Za-z]+")


def _sem_reembolso(s: str) -> str:
    """O texto (já sem acento) sem a menção de reembolso.

    Depois de "reembolso" saem as palavras só de letras, no máximo cinco;
    para antes disso em palavra com dígito, numa das `PARADAS_DO_REEMBOLSO`
    e em pontuação — "REEMBOLSO FULANO - CIMENTO" guarda o "CIMENTO". O
    separador colado na palavra ("Reembolso: Fulano") vai junto."""
    pedacos = _PEDACOS.findall(_REEMBOLSO_ENTRE_PARENTESES.sub(" ", s))

    def proximo(i):
        while i < len(pedacos) and pedacos[i].isspace():
            i += 1
        return i

    saida, i = [], 0
    while i < len(pedacos):
        if not pedacos[i].casefold().startswith("reembols"):
            saida.append(pedacos[i])
            i += 1
            continue
        i += 1
        j = proximo(i)
        if j < len(pedacos) and pedacos[j] in (":", "-", "–", "—"):
            i = j + 1
        for _ in range(_MAX_PALAVRAS_DE_QUEM):
            j = proximo(i)
            if (j >= len(pedacos) or not _SO_LETRAS.fullmatch(pedacos[j])
                    or pedacos[j].upper() in PARADAS_DO_REEMBOLSO):
                break
            i = j + 1
        saida.append(" ")
    return "".join(saida)


def _e_inter(conta) -> bool:
    """A conta é do Inter? INTER como palavra inteira: "CONTA INTERNA" não é
    do Inter e fica no lado seguro. Com SICOOB no nome, é do Sicoob."""
    nome = relatorio.chave(conta or "")
    return (bool(re.search(r"\binter\b", nome))
            and not re.search(r"\bsicoob\b", nome))


def limite_da_descricao(conta) -> int:
    """Quantos caracteres cabem na descrição do banco desta conta."""
    return LIMITE_DESCRICAO_INTER if _e_inter(conta) else LIMITE_DESCRICAO


def _sem_hifen(palavras) -> list[str]:
    """O hífen colado entre dígitos vira " E ": "LT 10-11" sai "LT 10 E 11".
    O Sicoob não aceita "-" na descrição (dono, 14/10/2026), e partir em
    "LT 10 11" faria o Anexar ler "LT 10" — "10 E 11" é o que o casamento lê
    como "10-11" (`anexar.matcher._com_hifen`).

    "10 E 11" continua UMA palavra: o corte por tamanho (`_que_cabem`) leva
    ou deixa a faixa inteira. Partida em três, cabia "LT 10" — outro lote."""
    return [" E ".join(x for x in p.split("-") if x) for p in palavras]


#: Uma palavra do banco: letras e dígitos, mais o hífen COLADO entre dois
#: dígitos. "LT 10-11" partido em "LT 10 11" faz o casamento do Anexar ler
#: "LT 10" e anexar o comprovante no lote errado; o hífen que separa palavras
#: ("ESCRITORIO - X", "ESCRITORIO-X") continua saindo.
_PALAVRA = re.compile(r"(?:[A-Za-z0-9]|(?<=\d)-(?=\d))+")


def _palavras(texto, tirar_reembolso: bool = True) -> list[str]:
    """As palavras que vão ao banco: sem acento, sem menção de reembolso e só
    letra, número e o hífen entre dígitos — todo o resto é separador.

    O centro de custo passa com `tirar_reembolso=False`: ele é o nome do
    imóvel ou da obra no cadastro, não recado de quem lançou, e é por ele que
    o Anexar casa o comprovante."""
    s = relatorio.sem_acento(str(texto or ""))
    if tirar_reembolso:
        s = _sem_reembolso(s)
    return _PALAVRA.findall(s)


#: O ponto de milhar dentro do número da NF ou da OC ("1.234").
_PONTO_ENTRE_DIGITOS = re.compile(r"(?<=\d)\.(?=\d)")


def _palavras_do_numero(texto) -> list[str]:
    """As palavras do nº da NF ou da OC.

    Só o PONTO entre dígitos some sem virar espaço: "1.234" partido em
    "1 234" deixa de bater com a nota e com o casamento do Anexar. Barra e
    hífen entre dígitos separam números — "5678/5679" são duas notas, e
    juntá-las dava "56785679", um número que não existe —, então aqui o hífen
    colado também vira espaço, ao contrário do centro de custo."""
    s = _PONTO_ENTRE_DIGITOS.sub("", relatorio.sem_acento(str(texto or "")))
    return [p for palavra in _palavras(s) for p in palavra.split("-") if p]


def _que_cabem(palavras, espaco: int) -> list[str]:
    """As primeiras `palavras` que, juntas por espaço, cabem em `espaco`.
    Nunca corta palavra ao meio: um "LT 12" que vira "LT 1" aponta para outro
    lote, e a palavra ausente não engana ninguém."""
    saida, usado = [], 0
    for p in palavras:
        custo = len(p) + (1 if saida else 0)
        if usado + custo > espaco:
            break
        saida.append(p)
        usado += custo
    return saida


def _sem_sequencia(palavras, sequencia) -> list[str]:
    """`palavras` sem as ocorrências da `sequencia` (palavras inteiras, sem
    diferenciar caixa): o número do documento que a descrição já traz não se
    repete."""
    n = len(sequencia)
    alvo = [p.casefold() for p in sequencia]
    saida, i = [], 0
    while i < len(palavras):
        if n and [p.casefold() for p in palavras[i:i + n]] == alvo:
            i += n
            relatorio.tira_rotulo_de_nota(saida)
            continue
        saida.append(palavras[i])
        i += 1
    return saida


def descricao_para_colar(registro, conta, limite: int | None = None) -> str:
    """A descrição que o botão "Copiar" do HTML geral põe no campo do banco.

    Não é a `descricao` da planilha: aquela é para conferir, esta é para o
    extrato. Sai das peças soltas que `relatorio.partes_no_registro` pôs na
    linha — nunca da frase pronta, que teria de ser reparseada. As regras são
    do dono (14/09/2026):

    - o centro de custo sempre NA FRENTE: é por ele que o Anexar casa o
      comprovante com o lançamento;
    - NF e OC → "CC NF x OC y"; só OC → "CC OC y"; só NF → "CC NF x"; nenhuma
      das duas → "CC " + a descrição do lançamento, ou "CC C x M y" quando ela
      é de medição de mão de obra (a forma curta que a planilha já mostra);
    - água e luz continuam como na planilha (CC + descrição + OC): ali o
      "número da NF" é o da fatura e não identifica nada;
    - **documento sem OC** leva também a descrição do lançamento, entre o
      centro de custo e o documento: "CC desc NF x" / "CC desc x". Com OC
      nada muda; a descrição é a primeira a ser cortada e o documento nunca;
      número que a descrição já traz como palavra inteira não se repete
      (dono, 01/10/2026);
    - **"NF" só com nota fiscal anexada** no lançamento (`nf_anexada`): nem
      todo número de documento é nota (o da prefeitura, por exemplo). Sem a
      NF anexada, ou sem a chave no registro, o número fica sozinho: "CC x OC
      y" ou "CC x" (dono, 01/10/2026);
    - **ficha de arrecadação** (tributo, taxa, órgão público —
      `ocr_boleto.eh_arrecadacao`) também não rotula "NF": ela não tem
      cedente, então o campo do documento é só uma referência (o nº do DARF
      da Receita Federal, por exemplo), e "NF x" inventaria uma nota que não
      existe. O número continua na descrição, sozinho: "CC x OC y" ou "CC x"
      (dono, 22/09/2026);
    - sem menção de reembolso, sem acento e sem caractere especial (o hífen
      que separa palavras incluído; o COLADO entre dígitos, como em
      "LT 10-11", fica só no Inter — fora dele vira "LT 10 E 11", porque o
      Sicoob não aceita "-", dono 14/10/2026), e sem repetir o centro de
      custo que a descrição já traz; no
      nº da NF e da OC só o ponto entre dígitos some sem virar espaço
      ("1.234" é "1234", não "1 234"), e barra ou hífen separam números
      ("5678/5679" é "5678 5679");
    - no tamanho do banco (`limite_da_descricao`), cortando em fronteira de
      palavra. A NF e a OC NUNCA são cortadas — são o que liga o pagamento ao
      documento; quem cede é a descrição do lançamento e, se ainda não
      couber, o centro de custo.

    `limite` troca o tamanho do banco (`limite_da_descricao(conta)`): a
    remessa CNAB usa o do campo do layout (38 no Pix, 30 no boleto) e passa
    por esta MESMA função, para o documento nunca ser cortado lá também.
    """
    r = registro or {}
    editada = str(r.get("descricao_editada") or "").strip()
    if editada:
        # Escrita pelo dono na tela "Pagamentos do dia" (entrega 2). Vai como
        # ele escreveu, só limpa e no tamanho do banco; a tela avisa antes de
        # gravar se ela perdeu o centro de custo ou o documento no fim
        # (`tela_do_dia.conferencia.aviso_de_casamento`). Registro sem a
        # chave — todos os da Remessa — segue o caminho de sempre abaixo.
        tirar = (lambda ps: ps) if _e_inter(conta) else _sem_hifen
        espaco = limite_da_descricao(conta) if limite is None else limite
        return " ".join(_que_cabem(tirar(_palavras(editada)), espaco))
    utilidade = bool(r.get("utilidade"))
    # Fora do Inter (o Sicoob, e a remessa CNAB, que é do Sicoob e chega com
    # `conta=None`) a descrição não leva "-" nenhum (dono, 14/10/2026).
    hifen = (lambda ps: ps) if _e_inter(conta) else _sem_hifen
    cc = hifen(_palavras(cc_compacto(r.get("centro_custo")), tirar_reembolso=False))
    nf = [] if utilidade else _palavras_do_numero(r.get("nf"))
    oc = _palavras_do_numero(r.get("oc_da_descricao"))
    # Arrecadação não tem cedente nem Nota Fiscal atrás: rotular o número
    # de "NF" inventaria um documento que não existe.
    arrecadacao = (r.get("tipo") == "Boleto"
                  and ocr_boleto.eh_arrecadacao(r.get("dados") or ""))
    # "NF" só com nota fiscal anexada (`nf_anexada`, de
    # `relatorio.tem_nf_anexada`); registro sem a chave fica SEM rótulo: não
    # inventa documento (dono, 01/10/2026).
    rotula_nf = bool(r.get("nf_anexada")) and not arrecadacao
    fixos = ((["NF", *nf] if rotula_nf else nf) if nf else []) + \
            (["OC", *oc] if oc else [])
    medicao = (None if utilidade or fixos
               else relatorio.contrato_e_medicao(r.get("descricao_lancamento")))
    if medicao:
        # Mão de obra: a forma curta da planilha, que também não se corta.
        fixos = ["C", *_palavras_do_numero(medicao[0]),
                 "M", *_palavras_do_numero(medicao[1])]

    # Documento SEM OC leva também a descrição do lançamento, entre o centro
    # de custo e o documento (dono, 01/10/2026). Com OC nada muda, e a medição
    # de mão de obra continua na forma curta.
    com_descricao = bool(nf) and not oc and not relatorio.contrato_e_medicao(
        r.get("descricao_lancamento"))
    texto = []
    if utilidade or not fixos or com_descricao:
        texto = hifen(_palavras(r.get("descricao_lancamento")))
        n = len(cc)
        if n and [p.casefold() for p in texto[:n]] == [p.casefold() for p in cc]:
            texto = texto[n:]
        if com_descricao and relatorio.numero_tem_4_digitos(nf):
            # Só número de 4+ dígitos: o curto pode ser lote.
            texto = _sem_sequencia(texto, nf)

    limite = limite_da_descricao(conta) if limite is None else limite
    if len(" ".join(cc + texto + fixos)) > limite:
        resto = cc + fixos
        texto = _que_cabem(texto, limite - len(" ".join(resto)) - (1 if resto else 0))
    if len(" ".join(cc + texto + fixos)) > limite:
        cc = _que_cabem(cc, limite - len(" ".join(fixos)) - (1 if fixos else 0))
    return " ".join(cc + texto + fixos)


def cc_compacto(centro_custo) -> str:
    """Rateio entre imóveis vizinhos numa forma curta (dono, 28/10/2026:
    "muito grande a descrição"): "X QD 1 LT 7A | X QD 1 LT 7B" vira
    "X QD 1 LT 7A 7B". O primeiro fica inteiro — é ele que o Anexar acha na
    descrição (`matcher._features`) — e cada um dos seguintes vira só a
    última palavra, MAS só quando ele é igual ao primeiro em todo o resto
    (mesma quadra, outro lote). Qualquer outra diferença ("QD 01 LT 01 |
    QD 02 LT 02") entra inteiro: "QD 01 LT 01 02 LT 02" leria errado. Um
    centro de custo só não muda."""
    partes = [p.split() for p in str(centro_custo or "").split("|") if p.strip()]
    if len(partes) < 2:
        return str(centro_custo or "")
    primeiro = partes[0]
    saida = list(primeiro)
    for p in partes[1:]:
        mesmo_lugar = (len(p) == len(primeiro) > 1 and
                       [w.casefold() for w in p[:-1]] == [w.casefold() for w in primeiro[:-1]])
        saida.extend(p[-1:] if mesmo_lugar else p)
    return " ".join(saida)


def quem_recebe(registro) -> str:
    """O que vai na coluna do favorecido do HTML geral.

    No reembolso ("PAGAR PARA") o dinheiro vai para a PESSOA, não para o
    fornecedor do lançamento, e o HTML é o caminho de pagar à mão: com o
    fornecedor na coluna, quem paga por aqui erra o destinatário. É a mesma
    forma da coluna QUEM RECEBE da janela de confirmação
    (`confirmacao.Linha.quem_recebe`, que é propriedade de uma linha da
    janela e por isso não se chama daqui) — "<pessoa ou ?> (reembolso de
    <fornecedor>)" — e um teste confere que as duas continuam iguais. Cada
    nome passa por `para_colar` sozinho, porque ele tira os parênteses."""
    r = registro or {}
    favorecido = para_colar(r.get("favorecido"))
    if r.get("reembolso"):
        return (f"{para_colar(r.get('reembolso_nome')) or '?'} "
                f"(reembolso de {favorecido or '?'})")
    return favorecido


_ALEATORIA = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def dado_para_colar(tipo, dados) -> str:
    """O que o botão "Copiar" do dado de pagamento põe na área de transferência.

    Boleto vira só os dígitos. Pix copia-e-cola vai inteiro, como veio — tirar
    dele o que não é dígito (o que o script de fora fazia) destruía o código.
    E-mail em minúsculas; CPF/CNPJ/celular pontuados viram só dígitos.
    """
    d = str(dados or "").strip()
    if not d:
        return ""
    if regras.PIX_COPIA_COLA.search(re.sub(r"\s+", "", d)):
        return d
    if "@" in d:
        return d.lower()
    # Antes da contagem: 1 em cada 100 chaves aleatórias tem 10, 11 ou 14
    # algarismos e saía só com eles — cara de telefone, CPF ou CNPJ de outra
    # pessoa (revisão de dinheiro, 03/12/2026).
    if _ALEATORIA.fullmatch(d):
        return d
    digitos = re.sub(r"\D", "", d)
    if str(tipo or "") == "Boleto":
        return digitos
    if len(digitos) in (10, 11, 14):
        return digitos
    if re.fullmatch(r"[0-9a-fA-F-]{20,40}", d):
        return d                         # chave aleatória
    return digitos or d


def _texto(valor) -> str:
    """Nome legível de um campo que pode vir string, dict ou lista."""
    if not valor:
        return ""
    if isinstance(valor, str):
        return re.sub(r"\s+", " ", valor).strip()
    if isinstance(valor, (int, float)):
        return str(valor)
    if isinstance(valor, list):
        return " | ".join(t for t in (_texto(v) for v in valor) if t)
    if isinstance(valor, dict):
        for chave in ("name", "description", "workName", "taskName"):
            texto = valor.get(chave)
            if isinstance(texto, str) and texto.strip():
                return re.sub(r"\s+", " ", texto).strip()
    return ""


def _br(d: date) -> str:
    return f"{d:%d/%m/%Y}"


def rotulo_periodo(ini: date, fim: date) -> str:
    """O mesmo sufixo do `.xlsx` do passo 2: `2026-09-01` ou
    `2026-09-01_a_2026-09-10`."""
    return f"{ini:%Y-%m-%d}" if ini == fim else f"{ini:%Y-%m-%d}_a_{fim:%Y-%m-%d}"


# --------------------------------------------------------------------------
# As linhas
# --------------------------------------------------------------------------
def total_da_conta(regs) -> Decimal:
    return sum((dinheiro(r.get("valor")) for r in regs), Decimal("0.00"))


def _chave_de_repeticao(tipo, dado_limpo: str) -> str:
    """Identidade do que o dono cola no banco, para achar a MESMA cobrança em
    duas linhas: boleto = só os dígitos da linha digitável (>= 20, para uma
    chave curta nunca contar); Pix copia-e-cola = o código inteiro. Chave Pix
    comum (CPF, e-mail) repetida é legítima (várias NFs do mesmo fornecedor)
    e não entra."""
    d = str(dado_limpo or "")
    if not d:
        return ""
    if regras.PIX_COPIA_COLA.search(re.sub(r"\s+", "", d)):
        return "pix:" + re.sub(r"\s+", "", d)
    if str(tipo or "") == "Boleto":
        dig = re.sub(r"\D", "", d)
        if len(dig) < 20:
            return ""
        # Linha digitável (47/48) e código de barras (44) do mesmo boleto
        # têm de dar a mesma chave: tudo vira o código de barras de 44.
        barras = dig if len(dig) == 44 else ocr_boleto.codigo_de_barras(dig)
        return "bol:" + (barras or dig)
    return ""


def _norm(texto) -> str:
    """Sem acento (NFKD, também de entrada já decomposta), maiúsculas e
    espaços colapsados: a grafia do status/obs não decide o bloqueio."""
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t).strip().upper()


def _motivo_do_bloqueio(r: dict) -> str:
    """Por que a linha não pode ser copiada às cegas (vazio = livre). "JÁ PAGO"
    entra: copiar o boleto/Pix de quem já pagou é pagar de novo."""
    status = _norm(r.get("status"))
    obs = _norm(r.get("obs"))
    motivos = []
    if status.startswith("JA PAGO"):
        motivos.append("já pago — não pagar de novo")
    if status.startswith("ATENCAO"):
        resto = re.sub(r"^\S+[\s\-:–—]*", "",
                       str(r.get("status") or "").strip())
        motivos.append(resto or "atenção")
    if "PAGAR A MAO" in obs:
        motivos.append("pagar à mão (a observação manda pagar outra pessoa)")
    if r.get("parcial"):
        motivos.append("boleto parcial: não pagar pela linha")
    if r.get("valor_diverge") and "diverge" not in " ".join(motivos).lower():
        motivos.append("valor do boleto diverge do lançamento")
    return "; ".join(motivos)


def _vencimento(registro, dia: date | None) -> tuple[str, bool]:
    """("dd/mm/aaaa", vencido?) do `registro["vencimento"]` (ISO, de
    `relatorio.montar_registros`). Sem data — a linha à mão, o registro
    antigo — sai ("", False), e o HTML mostra "—". Vencido = antes do `dia`
    do HTML; sem `dia`, nada é vencido."""
    d = relatorio.para_data(registro.get("vencimento"))
    if not d:
        return "", False
    return _br(d), bool(dia and d < dia)


def contas_do_html_geral(resultado, dia: date | None = None) -> list[dict]:
    """As contas do passo 2, uma entrada por linha das abas por conta.

    `dia`: o dia do HTML (o primeiro do período); vencimento anterior a ele
    sai marcado `vencido` (dono, 23/10/2026).

    A conta de pessoa física nunca entra aqui: ela não chega a
    `Resultado.contas` (é conta de ajuste, `relatorio.CONTAS_IGNORAR`), e o
    filtro abaixo é só a garantia de que, se um dia chegar, continua indo
    para o HTML dela e não para este."""
    contas = []
    for nome, regs in (getattr(resultado, "contas", None) or {}).items():
        if e_conta_pf(nome) or not regs:
            continue
        entradas = []
        for r in regs:
            tipo = str(r.get("tipo") or "-")
            id_ = str(r.get("id") or "")
            # O pagamento À MÃO da tela "Pagamentos do dia" (só ela põe a
            # chave `a_mao`): o mesmo lançamento pode estar na lista do dia, e
            # o id é a chave do "já paguei" e do "Conferido" desta página —
            # "<lançamento>#mao:<n>", e o link continua o do lançamento.
            # Registro sem a chave (todos os da Remessa) não muda.
            a_mao = str(r.get("a_mao") or "")
            # A linha de um lançamento dividido em N boletos
            # (`boletos_somados`) leva a SUA linha digitável no id (dígitos,
            # a chave estável da parte; na falta, o "k/N"): é a chave do "já
            # paguei" (`rowKey`) e do "Conferido". Nunca a posição na lista.
            # Não colide com "#mao:<n>" (dígitos x "mao:") nem entre partes.
            parte = str(r.get("parte_linha") or r.get("parte") or "")
            vencimento, vencido = _vencimento(r, dia)
            venc_data = relatorio.para_data(r.get("vencimento"))
            entradas.append({
                "id": (f"{id_}#{a_mao}" if id_ else a_mao) if a_mao
                else (f"{id_}#{parte}" if id_ and parte else id_),
                # Sem id não há para onde ir: link vazio, sem botão na tela.
                "link": URL_LANCAMENTO + id_ if id_ else "",
                # Só para a checagem de repetição abaixo (sai antes de devolver):
                # as partes do MESMO lançamento dividido herdam as chaves
                # extras (Pix do QR, linha da guia) e não são repetição.
                "_lancamento": id_ if (parte and id_ and not a_mao) else "",
                "tipo": tipo,
                # Coluna VENC.: "dd/mm/aaaa" ou "" (o HTML mostra "—").
                "vencimento": vencimento,
                "vencido": vencido,
                # Há quantos dias venceu (0 quando não venceu): o HTML diz
                # "VENCIDO HÁ N DIAS" para quem confere se já não foi pago.
                "dias_vencido": (dia - venc_data).days if vencido else 0,
                "dados_original": str(r.get("dados") or ""),
                "dados_limpo": dado_para_colar(tipo, r.get("dados")),
                # O Pix do QR Code do boleto, num segundo "Copiar" (dono,
                # 08/10/2026). Copia-e-cola vai inteiro (`dado_para_colar`).
                "pix_qr": dado_para_colar("Pix", r.get("pix_qr")),
                # As OUTRAS identidades da mesma cobrança, para a checagem de
                # repetição: o Pix do QR do boleto e a linha da guia que virou
                # Pix (revisão de dinheiro, 08/10/2026).
                "chaves_extra": [k for k in (
                    _chave_de_repeticao("Pix", dado_para_colar("Pix", r.get("pix_qr"))),
                    _chave_de_repeticao("Boleto", r.get("linha_da_guia")),
                ) if k],
                "valor": valor_para_colar(r.get("valor")),
                "centavos": centavos(r.get("valor")),
                "descricao": descricao_para_colar(r, nome),
                "favorecido": quem_recebe(r),
                "status": str(r.get("status") or ""),
                "conferencia": str(r.get("conferencia") or ""),
                "obs": str(r.get("obs") or ""),
                "bloqueio": _motivo_do_bloqueio(r),
            })
            entradas[-1].update(qr_do_pix(entradas[-1], r))
            # O nível da linha (spec de 19/11/2026): só mostra; o bloqueio do
            # Copiar acima continua o mesmo.
            entradas[-1].update(nivel.para_o_html(
                nivel.nivel_da_linha(r, bloqueio=entradas[-1]["bloqueio"], vencido=vencido), r))
        # Vencido PRIMEIRO na lista da conta, o mais antigo no topo (dono,
        # 09/11/2026: "traz ele primeiro na lista do banco … pra eu verificar
        # se realmente não foi pago"). Ordenação estável: entre os vencidos
        # do mesmo dia e entre os não vencidos, a ordem de sempre fica.
        entradas.sort(key=lambda e: (0, -e["dias_vencido"]) if e["vencido"] else (1, 0))
        contas.append({"nome": str(nome),
                       "total": reais(total_da_conta(regs)).replace("R$ ", "", 1),
                       "vencidos": sum(1 for e in entradas if e["vencido"]),
                       "entries": entradas})
    # C2: a mesma linha digitável / Pix copia-e-cola em mais de um lançamento.
    por_chave: dict[str, list[dict]] = {}
    for c in contas:
        for e in c["entries"]:
            chaves = {_chave_de_repeticao(e["tipo"], e["dados_limpo"]),
                      *e.pop("chaves_extra", ())}
            for k in chaves - {""}:
                por_chave.setdefault(k, []).append(e)
    for grupo in por_chave.values():
        ids = {e["_lancamento"] or e["id"] or id(e) for e in grupo}
        if len(ids) > 1:
            m = (f"mesma linha digitável em {len(grupo)} lançamentos "
                 "— risco de pagar em dobro")
            for e in grupo:
                e["bloqueio"] = (e["bloqueio"] + "; " + m) if e["bloqueio"] else m
                nivel.rebaixar_no_html(e, m)
    for c in contas:
        for e in c["entries"]:
            e.pop("_lancamento", None)
    return contas


def qr_do_pix(e: dict, r: dict) -> dict:
    """O QR do Pix de uma linha das PJ, igual ao HTML das PF (dono, 13/11/2026):
    copia-e-cola que veio pronto, ou o montado pela chave. A descrição dentro
    é a das PF (`html_pf.descricao_do_pix`: cabe no limite sem cortar NF/OC
    nem palavra, e "LT 10-11" vira "10 E 11", que o Anexar lê) e o nome, no
    reembolso, é o da pessoa (`reembolso_nome`). Devolve {"pix_montado",
    "qr_svg"} ou {} (boleto, sem chave, chave de tipo incerto). Quem decide
    se MOSTRA é o HTML: linha com bloqueio não mostra código, como o Copiar."""
    if not str(e.get("tipo") or "").startswith("Pix"):
        return {}
    from . import html_pf  # html_pf importa este módulo: import tardio
    dados = str(e.get("dados_limpo") or "").strip()
    if dados.startswith("000201") and html_pf.qr_pix.valido(dados):
        br = dados
    else:
        chave, _motivo = html_pf.chave_normalizada(dados, e.get("dados_original") or "")
        if not chave:
            return {}
        nome = (r.get("reembolso_nome") if r.get("reembolso") else "") or r.get("favorecido") or e.get("favorecido") or ""
        br = html_pf.pix_estatico(chave, (e.get("centavos") or 0) / 100, nome,
                                  html_pf.descricao_do_pix(r, chave))
    try:
        svg = html_pf._svg(br, "qr")
    except Exception:  # sem zxing-cpp: fica o copia-e-cola, sem o desenho
        svg = ""
    return {"pix_montado": br, "qr_svg": svg}


def movimentos_do_html(movimentos) -> list[dict]:
    """Os movimentos do dia (aporte, transferência entre contas, distribuição
    de lucros) como o HTML os lê: só de, para, tipo e valor. Quem vira linha
    de pagamento, pedido de aporte ou só informação é `aportes_nas_contas`.

    Não são `Resultado.contas`, então não vão para a remessa nem para a
    planilha (que leem o `Resultado`). Zero ou negativo fica de fora. Duas
    marcas da tela passam quando existem: `aviso` (não é para pagar, e por
    quê) e `propria` (a aba Regras diz que sai de conta nossa)."""
    linhas = []
    for m in movimentos or ():
        valor = m.get("valor")
        if valor is None or dinheiro(valor) <= 0:
            continue
        linhas.append({"de": str(m.get("de") or ""), "para": str(m.get("para") or ""),
                       "tipo": str(m.get("tipo") or ""),
                       "valor": valor_para_colar(valor), "centavos": centavos(valor),
                       **{k: m[k] for k in ("aviso", "propria") if m.get(k)}})
    return linhas


AVISO_SEM_CONTA = "conta de origem não está no HTML"
AVISO_AMBIGUO = "conta de origem ambígua"


def _chave_conta(nome) -> str:
    """A comparação de nome de conta de sempre (`util.norm_espaco`)."""
    import util
    return util.norm_espaco(str(nome or ""))


def _total_em_texto(texto) -> Decimal:
    """Lê de volta o total da conta ("1.234,56") que `contas_do_html_geral` escreveu."""
    try:
        return Decimal(str(texto).replace(".", "").replace(",", "."))
    except InvalidOperation:
        return Decimal("0.00")


#: (começo do tipo do movimento, etiqueta da linha, palavra da descrição,
#: prefixo do id). O id do aporte é o de antes: a marca PAGO sobrevive.
_ACOES = (("aporte", "Aporte", "APORTE", "aporte"),
          ("transf", "Transf.", "TRANSF", "transf"),
          ("distribui", "Distrib.", "DISTRIBUICAO", "distrib"))


def _acao(tipo):
    t = relatorio.sem_acento(str(tipo or "")).casefold().strip()
    return next((a for a in _ACOES if t.startswith(a[0])), None)


AVISO_JA_NO_ERP = ("há lançamento do Mais Controle de mesmo valor para quem recebe, "
                   "nesta conta: confira se não é o mesmo antes de pagar os dois")


def _ja_no_erp(linha: dict, entries) -> str:
    """O aviso, quando a conta já tem um lançamento do mesmo valor para a mesma
    chave ou o mesmo nome. Só avisa: nenhuma das duas sai da lista."""
    nomes = {_chave_conta(linha["favorecido"]), _chave_conta(linha["para"])} - {""}
    for e in entries:
        if e.get("centavos") == linha["centavos"] and (
                (linha["chave"] and e.get("dados_limpo") == linha["chave"])
                or _chave_conta(e.get("favorecido")) in nomes):
            return AVISO_JA_NO_ERP
    return ""


class Encaixe(NamedTuple):
    """Onde cada movimento do dia foi parar (`aportes_nas_contas`)."""
    restam: list       # só informativos, com o aviso do porquê
    pedidos: list      # aporte de fora: a mensagem para pedir (`pix_contas.pedido`)
    somado: Decimal    # o que entrou no total das contas
    quantos: int


def aportes_nas_contas(contas: list[dict], movimentos: list[dict], rotulo_de=None,
                       rotulos=(), cadastro=None) -> Encaixe:
    """Põe cada aporte, transferência e distribuição como LINHA DE PAGAMENTO da
    conta de onde o dinheiro SAI (`de`), com chave, valor, descrição e QR.

    Dono, 25/11/2026: "inclua os aportes dentro da lista e valor de pgtos da
    conta"; 03/12/2026, revogando o "só a informação" de 22/10: "as transf
    entre contas pode colocar na lista de pagamento de quem vai mandar, já
    deixei de transferir umas 2x … por não aparecer lá" e "faça a distribuição
    igual ao aporte". Por isso a conta do painel (`rotulos`) que manda e não
    tem pagamento no dia GANHA um bloco (`contas` é aumentada no lugar).

    `de` casa com o nome da conta do HTML, depois com o rótulo do painel dela
    (`rotulo_de(conta)`), pela comparação de sempre; mais de uma = ambíguo,
    nunca chuta. Aporte de quem não é conta do painel vira pedido. Tipo não
    declarado na aba Regras, origem que não se acha (também a do aporte que a
    Regras diz sair de conta nossa, `propria`) e o que a tela já mandou com
    `aviso` ficam informativos.

    A linha soma no total da conta, não tem nível e mora na chave PRÓPRIA
    `aportes`, nunca em `entries`: o "Conferir agendamentos" lê `entries`, e
    ela absorveria pendência de mesmo valor no banco. Nada disto entra em
    `Resultado.contas` (remessa e planilha)."""
    por_nome: dict[str, list[dict]] = {}
    por_rotulo: dict[str, list[dict]] = {}
    for c in contas:
        por_nome.setdefault(_chave_conta(c["nome"]), []).append(c)
        rot = _chave_conta(rotulo_de(c["nome"])) if rotulo_de else ""
        if rot:
            por_rotulo.setdefault(rot, []).append(c)
    do_painel = {_chave_conta(r): str(r) for r in rotulos or () if _chave_conta(r)}
    restam, pedidos, somado, quantos, vistos = [], [], Decimal("0.00"), 0, {}
    for m in movimentos:
        acao = _acao(m["tipo"])
        if acao is None or m.get("aviso"):
            restam.append(m)
            continue
        _comeco, etiqueta, palavra, prefixo = acao
        de = _chave_conta(m["de"])
        achadas = por_nome.get(de) or por_rotulo.get(de) or []
        if len(achadas) > 1:
            restam.append(dict(m, aviso=AVISO_AMBIGUO))
            continue
        if not achadas and de in do_painel:
            nova = {"nome": do_painel[de], "total": "0,00", "vencidos": 0, "entries": []}
            contas.append(nova)
            por_nome[de] = achadas = [nova]
        if not achadas:
            if prefixo == "aporte" and not m.get("propria"):
                pedidos.append(pix_contas.pedido(m, cadastro))
            else:
                restam.append(dict(m, aviso=AVISO_SEM_CONTA))
            continue
        conta = achadas[0]
        base = (prefixo, m["de"], m["para"], m["centavos"])
        vistos[base] = vistos.get(base, 0) + 1
        linha = {
            "id": f"{prefixo}:{m['de']}:{m['para']}:{m['centavos']}:{vistos[base]}",
            "aporte": True, "tipo": etiqueta, "valor": m["valor"],
            "centavos": m["centavos"], "de": m["de"], "para": m["para"],
            **pix_contas.dados_da_linha(palavra, m["de"], m["para"], m["centavos"],
                                        cadastro, limite_da_descricao(conta["nome"]))}
        linha["aviso"] = _ja_no_erp(linha, conta["entries"])
        conta.setdefault("aportes", []).append(linha)
        valor = Decimal(m["centavos"]) / 100
        conta["total"] = reais(_total_em_texto(conta["total"]) + valor).replace("R$ ", "", 1)
        somado += valor
        quantos += 1
    return Encaixe(restam, pedidos, somado, quantos)


def _palavras_do_nome(nome) -> list[str]:
    return re.findall(r"[A-Z0-9]+", relatorio.sem_acento(str(nome or "")).upper())


def e_reembolso_de(nome, pessoas) -> bool:
    """O `nome` escrito no reembolso é uma das `pessoas`?

    Casa por palavras do começo, sem acento nem caixa: "FULANO" e "FULANO
    SILVA NETO" casam com "FULANO SILVA" (o aviso às vezes traz só o primeiro
    nome, e o documento às vezes o nome inteiro); "FULANA" não casa com
    "FULANO", nem "FULANO PEREIRA" com "FULANO SILVA". Nome vazio nunca casa."""
    alvo = _palavras_do_nome(nome)
    if not alvo:
        return False
    for pessoa in pessoas or ():
        p = _palavras_do_nome(pessoa)
        n = min(len(p), len(alvo))
        if n and alvo[:n] == p[:n]:
            return True
    return False


def tirar_reembolsos(resultado, lancamentos, pessoas, overviews=None, incluidos=(),
                     so_pessoa_fisica=False):
    """(resultado, lancamentos, tirados) sem os reembolsos das `pessoas`.

    `tirados` é a lista do que saiu, uma frase por linha ("FAVORECIDO — R$ x
    — reembolso para Y"), para o Registro dizer QUEM saiu e não só quantos:
    o nome casa pelo começo, e um homônimo tirado por engano tem de aparecer
    para quem paga pelo HTML (revisão de dinheiro, 14/10/2026).

    Pedido do dono (14/10/2026): ao gerar o HTML o app pergunta se entram
    os reembolsos dos nomes do `confirmar_antes.json`; "não" tira as linhas
    deles dos DOIS HTMLs. No geral, a linha é reembolso de alguém pelo
    `reembolso_para` do registro (aviso "PAGAR PARA" ou "REEMBOLSO <nome>" no
    documento); no de pessoa física, pelo nome depois de "REEMBOLSO" no nº do
    documento. Nada é apagado de `self.resultado`: a planilha e a remessa
    continuam com o que o passo 2 confirmou — só o HTML deixa as linhas de
    fora. `incluidos`: os ids que o dono pôs de volta um a um (10/11/2026).

    `so_pessoa_fisica` (revisão de dinheiro, 18/11/2026): a tela do dia já
    tira os reembolsos das contas PJ pela caixa — só das que precisam de
    aporte —, e aqui tirar de novo apagaria do HTML o reembolso que a conta
    com saldo paga, que continuaria na planilha e na remessa. Com ele, o
    `resultado` volta intacto e só a lista de pessoa física é filtrada."""
    incluidos = {str(i) for i in (incluidos or ())}
    pessoas = [p for p in (pessoas or ()) if str(p).strip()]
    if not pessoas:
        return resultado, list(lancamentos or ()), []
    tirados = []
    contas = {}
    for nome, regs in ({} if so_pessoa_fisica else
                       (getattr(resultado, "contas", None) or {})).items():
        ficam = []
        for r in regs:
            if (str(r.get("id") or "") not in incluidos
                    and e_reembolso_de(r.get("reembolso_para"), pessoas)):
                tirados.append(f"{r.get('favorecido') or '?'} — "
                               f"{reais(r.get('valor') or 0)} — reembolso para "
                               f"{r.get('reembolso_para')}")
            else:
                ficam.append(r)
        if ficam:
            contas[nome] = ficam
    novo = (resultado if so_pessoa_fisica else
            resultado._replace(contas=contas) if hasattr(resultado, "_replace") else resultado)
    ficam_pf = []
    for item in lancamentos or ():
        overview = (overviews or {}).get(str(item.get("id"))) or {}
        quem = (relatorio.quem_o_documento_diz_reembolsar(item, overview)
                if relatorio.documento_declara_reembolso(item, overview) else "")
        if (e_conta_pf(relatorio.nome_da_conta(item)) and not item.get("paid")
                and str(item.get("id") or "") not in incluidos
                and e_reembolso_de(quem, pessoas)):
            tirados.append(f"{_texto(item.get('paidTo')) or '?'} — "
                           f"{reais(relatorio.valor_do_item(item))} — "
                           f"reembolso para {quem} (pessoa física)")
            continue
        ficam_pf.append(item)
    return novo, ficam_pf, tirados


def sem_os_segurados(lancamentos, segurados) -> tuple[list[dict], str]:
    """`(os que ficam, linha do Registro)`: tira do HTML da pessoa física o que
    a aba Pagamentos do dia segura. A linha é "" quando nada em aberto da
    pessoa física saiu — item escondido sem aviso é dinheiro que se perde."""
    segurados = {str(i) for i in segurados or ()}
    fora = [i for i in lancamentos or () if str(i.get("id")) in segurados]
    ficam = [i for i in lancamentos or () if str(i.get("id")) not in segurados]
    pf = [i for i in fora if not i.get("paid") and e_conta_pf(relatorio.nome_da_conta(i))]
    if not pf:
        return ficam, ""
    total = sum((dinheiro(relatorio.valor_do_item(i)) for i in pf), Decimal(0))
    return ficam, (f"  - fora do HTML da pessoa física: {len(pf)} item(ns), {reais(total)} "
                   "(adiantado, já agendado ou desmarcado). Adiantado de pessoa física sai "
                   "pela aba PF e Moura Dantas.")


def itens_pessoa_fisica(lancamentos, anexos=None,
                        vencimento_padrao: date | None = None) -> list[dict]:
    """Os lançamentos A PAGAR da conta de pessoa física, no formato do modelo.

    Saem da lista do passo 1 (`mc_api.listar_a_pagar`), que já traz o que a
    aba NÃO ENTRARAM não traz: vencimento (`plannedDate`), categoria
    (`category`), nº do documento (`documentNumber`) e centro de custo
    (`costCentreDetails[].workName`). O ITEM do centro de custo e a condição
    de pagamento não estão provados nessa lista: são lidos se vierem
    (`taskName`/`task`, `paymentCondition`) e, se não, o item fica vazio e a
    condição sai "À Vista", como o script de fora fazia.
    """
    itens = []
    for n, item in enumerate(lancamentos or ()):
        if item.get("paid") or not e_conta_pf(relatorio.nome_da_conta(item)):
            continue
        files = (anexos or {}).get(str(item.get("tradePayableId"))) or []
        venc = relatorio.data_do_item(item) or vencimento_padrao
        cc = []
        for c in item.get("costCentreDetails") or []:
            if not isinstance(c, dict):
                continue
            obra = _texto(c.get("workName"))
            etapa = re.sub(r"^Item\s+", "", _texto(c.get("taskName") or c.get("task")),
                           flags=re.I)
            par = {"obra": obra, "item": etapa}
            if (obra or etapa) and par not in cc:
                cc.append(par)
        valor = dinheiro(relatorio.valor_do_item(item))
        itens.append({
            "id": str(item.get("id") or f"sem-id-{n}"),
            "favorecido": _texto(item.get("paidTo")),
            "centavos": centavos(valor),
            "valor": valor_para_colar(valor),
            "metodo": relatorio.tipo_de_pagamento(item, files) or "-",
            "dados": _texto(item.get("paidToBankAccount")),
            "descricao": _texto(item.get("description")),
            "categoria": _texto(item.get("category")),
            "condicao": _texto(item.get("paymentCondition")) or "À Vista",
            "conta": relatorio.nome_da_conta(item),
            "doc": _texto(item.get("documentNumber")),
            "obras": relatorio.centro_de_custo(item),
            "cc": cc,
            "venc": venc.isoformat() if venc else "",
            "venc_br": _br(venc) if venc else "",
            "venc_do_erp": bool(relatorio.data_do_item(item)),
        })
    itens.sort(key=lambda i: (i["venc"], i["favorecido"].lower(), i["obras"],
                              i["centavos"]))
    return itens


def ler_extras(pastas) -> tuple[str, list[str]]:
    """O logotipo (data URI) e as linhas do rodapé, se houver arquivo.

    Procura nas `pastas` na ordem dada — a da planilha primeiro, depois a do
    app. Nada disso é obrigatório: faltando, o PDF sai sem logotipo e sem
    rodapé, e o Registro diz qual arquivo pôr onde."""
    logo, rodape = "", []
    for pasta in pastas or ():
        if not pasta:
            continue
        pasta = Path(pasta)
        if not logo:
            for nome in NOMES_LOGO:
                arq = pasta / nome
                try:
                    if arq.is_file() and arq.stat().st_size <= _LOGO_MAX:
                        logo = ("data:image/png;base64,"
                                + base64.b64encode(arq.read_bytes()).decode("ascii"))
                        break
                except OSError:
                    continue
        if not rodape:
            arq = pasta / NOME_RODAPE
            try:
                if arq.is_file():
                    rodape = [linha.strip() for linha in
                              arq.read_text(encoding="utf-8-sig").splitlines()
                              if linha.strip()][:_RODAPE_MAX_LINHAS]
            except (OSError, UnicodeDecodeError):
                rodape = []
    return logo, rodape


# --------------------------------------------------------------------------
# Os dois HTMLs
# --------------------------------------------------------------------------
def _preencher(modelo: str, valores: dict) -> str:
    """Troca os `__NOME__` numa passada só: o que entra não é relido, então
    um favorecido chamado `__DATA__` não vira outra coisa."""
    return _PLACEHOLDER.sub(
        lambda m: valores.get(m.group(1), m.group(0)), modelo)


def html_geral(contas: list[dict], ini: date, fim: date, movimentos=(), pedidos=()) -> str:
    """`movimentos` e `pedidos`: o `restam` e o `pedidos` de `aportes_nas_contas`."""
    titulo = _br(ini) if ini == fim else f"{_br(ini)} a {_br(fim)}"
    return _preencher(modelos_html.MODELO_GERAL, {
        "TITULO": escapar(titulo),
        "SUB": escapar(SUBTITULO_GERAL),
        "JSON": json_para_script({"contas": contas, "movimentos": list(movimentos or ()),
                                  "pedidos": list(pedidos or ())}),
        "STORAGE": json_para_script(f"pagamentos_{rotulo_periodo(ini, fim)}"),
    })


def html_pessoa_fisica(itens: list[dict], ini: date, fim: date, hoje: date,
                       logo: str = "", rodape=()) -> str:
    cfg = {"hoje": hoje.isoformat(), "hoje_br": _br(hoje),
           "ini_br": _br(ini), "fim_br": _br(fim),
           "periodo": rotulo_periodo(ini, fim), "conta": CONTA_PF,
           "logo": logo or "", "rodape": list(rodape or ())}
    return _preencher(modelos_html.MODELO_PF, {
        "HOJE_BR": escapar(_br(hoje)),
        "INI_BR": escapar(_br(ini)),
        "FIM_BR": escapar(_br(fim)),
        "CFG": json_para_script(cfg),
        "DATA": json_para_script(itens),
    })


class Gerados(NamedTuple):
    """O que o botão gravou — e o que ele escreve no Registro da aba."""
    geral: Path
    pessoa_fisica: Path
    contas: int
    linhas: int
    total: Decimal
    linhas_pf: int
    total_pf: Decimal
    #: {campo: quantos lançamentos de PF saíram sem ele}
    pf_sem: dict
    tem_logo: bool
    tem_rodape: bool
    #: Os movimentos do dia que NÃO viraram linha nem pedido (fora de `total`).
    movimentos: int = 0
    total_movimentos: Decimal = Decimal("0.00")
    #: Aportes, transferências e distribuições postos na lista da conta que
    #: manda; JÁ somam em `total`.
    aportes_na_conta: int = 0
    total_aportes_na_conta: Decimal = Decimal("0.00")
    #: Aportes a pedir a quem é de fora (fora de `total`).
    pedidos: int = 0
    total_pedidos: Decimal = Decimal("0.00")
    #: O que falta no `pix_contas.json`, uma frase por conta.
    faltas_pix: tuple = ()

    def registro(self) -> list[str]:
        def caminho(p):
            return str(p).replace("\\", "/")
        linhas = [
            "",
            "HTML dos pagamentos (provisório, até a remessa CNAB virar o "
            "caminho do dia):",
            f"  geral: {self.contas} conta(s), {self.linhas} lançamento(s), "
            f"{reais(self.total)}  ->  {caminho(self.geral)}",
            f"  pessoa física: {self.linhas_pf} lançamento(s), "
            f"{reais(self.total_pf)}  ->  {caminho(self.pessoa_fisica)}",
        ]
        if self.aportes_na_conta:
            linhas.append(f"  {self.aportes_na_conta} aporte(s), transferência(s) e "
                          f"distribuição(ões) como pagamento na conta que manda "
                          f"(somam no total dela e no geral; fora da remessa): "
                          f"{reais(self.total_aportes_na_conta)}")
        if self.pedidos:
            linhas.append(f"  aportes a pedir (de fora; fora do total): {self.pedidos}, "
                          f"{reais(self.total_pedidos)}")
        if self.movimentos:
            linhas.append(f"  [!] movimentos do dia sem conta certa, só informados no HTML "
                          f"(fora do total e da remessa): {self.movimentos}, "
                          f"{reais(self.total_movimentos)}")
        linhas.extend(f"  [!] {f}" for f in self.faltas_pix)
        faltas = [f"{n} sem {campo}" for campo, n in self.pf_sem.items() if n]
        if faltas:
            linhas.append("  (pessoa física: " + " · ".join(faltas) + ")")
        if self.linhas_pf and not self.tem_logo:
            linhas.append(f"  sem logotipo no PDF: ponha {NOMES_LOGO[0]} ao lado "
                          "da planilha")
        if self.linhas_pf and not self.tem_rodape:
            linhas.append(f"  sem rodapé no PDF: ponha {NOME_RODAPE} ao lado da "
                          "planilha (uma linha por linha do rodapé)")
        return linhas


def e_conta_moura_dantas(nome) -> bool:
    return "MOURA DANTAS" in " ".join(str(nome or "").upper().split())


def ordenar_contas(contas: list[dict], primeiras=()) -> list[dict]:
    """A ordem das contas no HTML (dono, 28/10/2026): primeiro as que aportam
    ou distribuem no dia (`primeiras`, nomes do ERP já na ordem — a principal
    na frente), depois as demais por quantidade de pagamentos, da maior para
    a menor; empate fica em ordem alfabética. Nome de `primeiras` que não está
    em `contas` é ignorado."""
    def chave(nome) -> str:
        return " ".join(str(nome or "").upper().split())

    posicao = {}
    for nome in primeiras or ():
        posicao.setdefault(chave(nome), len(posicao))
    # MOURA DANTAS sempre por último, mesmo aportando no dia (dono,
    # 13/11/2026: "sempre sempre, pq são acessos separados" no banco).
    return sorted(contas, key=lambda c: (
        e_conta_moura_dantas(c["nome"]),
        posicao.get(chave(c["nome"]), len(posicao)),
        -len(c["entries"]), chave(c["nome"])))


def gravar(resultado, lancamentos, anexos, pasta, ini: date, fim: date,
           hoje: date | None = None, pastas_extras=(), movimentos=(),
           primeiras=(), rotulo_de=None, rotulos=(), cadastro=None) -> Gerados:
    """Grava os dois HTMLs na `pasta` (a da planilha) e devolve o resumo.

    `resultado` é o `Resultado` do passo 2; `lancamentos` e `anexos` são os
    do passo 1. `pastas_extras` diz onde procurar o logotipo e o rodapé
    (sem ela, só na própria `pasta`). `movimentos`: os movimentos do
    dia ({de, para, tipo, valor}), que viram linha de pagamento da conta que
    manda ou pedido de aporte (`aportes_nas_contas`; `rotulo_de` dá o rótulo
    do painel da conta do ERP, `rotulos` são todos os do painel e `cadastro`
    é o de `pix_contas.carregar`)."""
    hoje = hoje or date.today()
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    periodo = rotulo_periodo(ini, fim)

    contas = contas_do_html_geral(resultado, dia=ini)
    movs, pedidos, total_aportes, n_aportes = aportes_nas_contas(
        contas, movimentos_do_html(movimentos), rotulo_de, rotulos, cadastro)
    contas = ordenar_contas(contas, primeiras)     # depois: pode haver bloco novo
    faltas = [f"{e['para']}: {e['aviso_pix']}" for c in contas
              for e in c.get("aportes", ()) if e["aviso_pix"]]
    faltas += [f"{e['para']}: {e['aviso']}" for c in contas
               for e in c.get("aportes", ()) if e["aviso"]]
    faltas += [f"{p['titulo']}: {p['aviso']}" for p in pedidos if p["aviso"]]
    itens = itens_pessoa_fisica(lancamentos, anexos, vencimento_padrao=fim)
    logo, rodape = ler_extras(pastas_extras or (pasta,))

    geral = pasta / f"pagamentos_{periodo}.html"
    pf = pasta / f"pagamentos_pessoa_fisica_lancamento_{periodo}.html"
    geral.write_text(html_geral(contas, ini, fim, movs, pedidos), encoding="utf-8")
    pf.write_text(html_pessoa_fisica(itens, ini, fim, hoje, logo, rodape),
                  encoding="utf-8")

    regs = [r for nome, rs in (getattr(resultado, "contas", None) or {}).items()
            if not e_conta_pf(nome) for r in rs]
    return Gerados(
        geral=geral, pessoa_fisica=pf,
        contas=len(contas),
        linhas=sum(1 for c in contas for e in c["entries"] if not e.get("aporte")),
        total=total_da_conta(regs) + total_aportes,
        linhas_pf=len(itens),
        total_pf=sum((Decimal(i["centavos"]) / 100 for i in itens),
                     Decimal("0.00")),
        pf_sem={"vencimento no ERP": sum(1 for i in itens if not i["venc_do_erp"]),
                "categoria": sum(1 for i in itens if not i["categoria"]),
                "nº doc": sum(1 for i in itens if not i["doc"]),
                "centro de custo": sum(1 for i in itens if not i["obras"])},
        tem_logo=bool(logo), tem_rodape=bool(rodape),
        movimentos=len(movs), aportes_na_conta=n_aportes,
        total_aportes_na_conta=total_aportes,
        pedidos=len(pedidos), faltas_pix=tuple(dict.fromkeys(faltas)),
        total_pedidos=sum((Decimal(p["centavos"]) / 100 for p in pedidos),
                          Decimal("0.00")),
        total_movimentos=sum((Decimal(m["centavos"]) / 100 for m in movs),
                             Decimal("0.00")))
