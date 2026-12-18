# -*- coding: utf-8 -*-
"""
Relatório dos pagamentos do dia: uma aba de Excel por conta bancária.

Só regra de negócio e Excel. Quem fala com o ERP é o `mc_api.MCApi`; quem
mostra na tela é o `pagamentos_frame.py`. Assim isto aqui roda em teste sem
navegador nenhum.

O QUE CADA LINHA RESPONDE
-------------------------
"Como eu pago isto, e o documento anexado confere com o lançamento?"

  Tipo de Pgto   Boleto ou Pix — e o BOLETO GANHA sempre que houver um anexado
  Dados do Pgto  a linha digitável ou a chave Pix
  Valor
  Descrição      CENTRO DE CUSTO  NF <nº>  OC <nº>
                 mão de obra:     CENTRO DE CUSTO  C <contrato>  M <medição>
                 água/luz:        CENTRO DE CUSTO  <descrição com UC e mês>
  Favorecido
  Status         APTO / ATENÇÃO / JÁ PAGO
  Conferência    o cruzamento documento × lançamento
  Obs            avisos, e a observação escrita no próprio lançamento

CRUZAMENTO: "DIVERGE" NÃO É "NÃO VERIFIQUEI"
--------------------------------------------
`DIVERGE` = o documento CONTRADIZ o lançamento (nº de NF diferente, CNPJ do
emitente diferente da chave Pix, UC de outra unidade). Vira ATENÇÃO.
`?` = não deu para verificar (anexo é foto, PDF sem texto, campo em branco).
Não vira alarme. Alarme falso ensina o usuário a ignorar alarme.
"""
from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import util                              # utilitário compartilhado (raiz)

# Irmãos, na mesma pasta.
from . import ocr_boleto
from . import qr_pix as qr_pix_mod     # `qr_pix` é nome de parâmetro aqui
from . import reembolso
from . import regras_pagamento as regras

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

try:
    import pdfplumber
except ImportError:                                   # pragma: no cover
    pdfplumber = None


# --------------------------------------------------------------------------
# Texto
# --------------------------------------------------------------------------
sem_acento = util.sem_acento


def chave(s: str | None) -> str:
    """Forma comparável usada AQUI dentro.

    Difere do `util.norm_espaco` de propósito: aqui a comparação é entre
    textos livres da API (método de pagamento, nome de conta como veio), e
    colapsar espaços internos deixaria dois valores diferentes iguais. O que
    importa é ser a mesma função dos dois lados da comparação."""
    return util.sem_acento(s).casefold().strip()


def brl(v) -> str:
    try:
        return ("R$ " + f"{float(v):,.2f}").replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return str(v)


def para_data(valor) -> date | None:
    """Aceita ISO, ISO com hora, dd/mm/aaaa e epoch em ms."""
    if valor in (None, ""):
        return None
    if isinstance(valor, (int, float)):
        try:
            return datetime.fromtimestamp(valor / 1000).date()
        except (OverflowError, OSError, ValueError):
            return None
    texto = str(valor).strip()
    for padrao in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(texto[:10], padrao).date()
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------
# Contas e período
# --------------------------------------------------------------------------
#: Casa contra a forma SEM ACENTO (a que `chave()` produz), e não contra o nome
#: cru. O nome vem do cadastro do ERP, digitado por gente: "APENAS LANCAMENTO"
#: sem cedilha escapava da regra, e a conta de ajuste nascia MARCADA na tela,
#: com os lançamentos dela entrando na planilha como aptos. Era a única
#: comparação de nome do módulo que ainda dependia de acento — todas as outras
#: passam por `chave()`.
CONTAS_IGNORAR = re.compile(r"APENAS\s+LANCAMENTO|APENAS\s+AJUSTE|ERRADA", re.I)

#: `dateField` do ERP -> campo correspondente no item devolvido.
_DATEFIELD_CAMPO = {"PLANNED": "plannedDate", "PAYMENT": "dateOfPayment",
                    "REFERENCE": "referenceDate", "DUE": "dueDate"}
_CAMPOS_DATA = ("plannedDate", "dueDate", "dateOfPayment", "referenceDate")


def data_do_item(item: dict, preferido: str = "plannedDate") -> date | None:
    for campo in [preferido, *_CAMPOS_DATA]:
        if campo in item:
            d = para_data(item[campo])
            if d:
                return d
    return None


def filtrar_periodo(lancamentos, inicio: date, fim: date,
                    campo: str = "plannedDate", log=print) -> list[dict]:
    """Rede de segurança: confere o período item a item, no cliente.

    Se a API ignorar o filtro de data, o relatório não pode sair errado em
    silêncio — os itens de fora são descartados e o programa avisa quantos.
    """
    dentro, fora, sem_data = [], 0, 0
    for item in lancamentos:
        d = data_do_item(item, campo)
        if d is None:
            sem_data += 1
            dentro.append(item)
        elif inicio <= d <= fim:
            dentro.append(item)
        else:
            fora += 1
    if fora:
        log(f"  [!] {fora} lançamento(s) fora de {inicio:%d/%m} a {fim:%d/%m} "
            f"descartados (a API ignorou o filtro de '{campo}').")
    if sem_data:
        log(f"  {sem_data} lançamento(s) sem data reconhecida; mantidos.")
    return dentro


def separar_pagos(lancamentos) -> tuple[list, list]:
    pagos = [i for i in lancamentos if i.get("paid")]
    return [i for i in lancamentos if not i.get("paid")], pagos


def nome_da_conta(item: dict) -> str:
    return ((item.get("tradePayableAccount") or {}).get("name") or "SEM CONTA").strip()


def conta_entra(conta: str, incluir=(), excluir=()) -> bool:
    """Casa por PEDAÇO do nome, sem acento e sem caixa. Excluir vence incluir."""
    alvo = chave(conta)
    if CONTAS_IGNORAR.search(alvo):
        return False
    if any(e in alvo for e in excluir):
        return False
    return not incluir or any(i in alvo for i in incluir)


def resumo_por_conta(lancamentos) -> list[tuple]:
    """[(conta, a_pagar, total, ja_pagos, ignorada)] ordenado por valor."""
    contas = defaultdict(lambda: [0, 0.0, 0])
    for it in lancamentos:
        c = contas[nome_da_conta(it)]
        if it.get("paid"):
            c[2] += 1
        else:
            c[0] += 1
            c[1] += valor_do_item(it)
    return sorted(((n, q, t, p, bool(CONTAS_IGNORAR.search(n)))
                   for n, (q, t, p) in contas.items()), key=lambda r: -r[2])


# --------------------------------------------------------------------------
# Valor e tipo de pagamento
# --------------------------------------------------------------------------
def valor_do_item(item: dict) -> float:
    """`remainingValue` é o que FALTA pagar: vem 0.0 em título já quitado, e
    aí o valor real está em sumOfPaidValues."""
    for campo in ("remainingValue", "sumOfPaidValues", "sumOfPaids", "plannedValue"):
        try:
            v = float(item.get(campo) or 0)
        except (TypeError, ValueError):
            continue
        if v:
            return v
    return 0.0


def ja_pago_do_item(item: dict) -> float:
    """Quanto deste título já foi pago ANTES — 0 quando ele não é parcial.

    O ERP aceita quitar um título em vezes: `paids` é lista, e nos 1.118
    lançamentos de 25/07 a 12/08/2026 dezessete tinham dois pagamentos (a
    um deles, por exemplo: R$ 2.470 em 27/07 e R$ 4.000 em 03/08 do
    mesmo título de R$ 6.470). Todos com o MESMO favorecido — o ERP não sabe
    pagar um título a duas pessoas, e a entrada de `paids` nem campo de
    favorecido tem.

    Isto existe para uma coisa só: o boleto anexado traz o valor CHEIO, e o
    lançamento traz o que FALTA. Sem somar os dois, a conferência de valor
    acusa divergência numa segunda parcela perfeitamente normal.

    Título quitado devolve 0 de propósito: ali o `valor_do_item` já devolve o
    total pago, e somar de novo daria o dobro.
    """
    try:
        if not float(item.get("remainingValue") or 0):
            return 0.0
    except (TypeError, ValueError):
        return 0.0
    for campo in ("sumOfPaidValues", "sumOfPaids"):
        try:
            v = float(item.get(campo) or 0)
        except (TypeError, ValueError):
            continue
        if v:
            return v
    return 0.0


_E_BOLETO = re.compile(r"boleto|blt|cobran|febraban|fatura", re.I)
_NAO_E_BOLETO = re.compile(
    r"nota fiscal|nfe|danfe|recibo|comprovante|contrato|medi[çc][ãa]o|qr\s*code|pagar\s*para",
    re.I)


def _rotulo(f: dict) -> str:
    return f"{f.get('filename') or ''} {f.get('tagName') or ''}"


_NAO_E_NOTA = re.compile(
    r"comprovante|contrato|medi[çc][ãa]o|qr\s*code|pagar\s*para", re.I)
# Marca FORTE de nota no rótulo: sozinha basta, até num anexo de boleto.
_NF_FORTE = r"nota\s*fiscal|DANFE|(?<![A-Za-z])NFS?-?e(?![A-Za-z])"
_ROTULO_NF_FORTE = re.compile(_NF_FORTE, re.I)
# Marca FRACA: a sigla NF/NFS solta ("NF 1234.pdf", "nf1234", "NFS 12").
_ROTULO_DE_NF = re.compile(
    _NF_FORTE + r"|(?<![A-Za-z])NFS?(?![A-Za-z])", re.I)
_MARCA_DE_NOTA = re.compile(r"DANFE|NOTA\s+FISCAL|(?<![A-Za-z])NFS?-?e(?![A-Za-z])",
                            re.I)
# Chave de acesso: 11 grupos de 4 dígitos (agrupamento da DANFE)...
_CHAVE_NFE_AGRUPADA = re.compile(r"(?<!\d)(?:\d{4} ){10}\d{4}(?!\d)")
# ...ou 44 dígitos colados, MAS só com a expressão "chave de acesso" perto: o
# código de barras de boleto também tem 44 dígitos.
_CHAVE_COM_PALAVRA = re.compile(r"chave\s+de\s+acesso\D{0,40}(?:\d[\s.]?){43}\d", re.I)


def _texto_confirma_nota(texto: str) -> bool:
    """O TEXTO extraído do anexo mostra que ali há uma nota fiscal?

    DANFE, NOTA FISCAL, NF-e/NFS-e, a chave de acesso agrupada (11 x 4) ou a
    expressão "chave de acesso" seguida dos 44 dígitos. 44 dígitos soltos NÃO
    bastam: o código de barras do boleto tem 44 (dono, 01/10/2026)."""
    return bool(texto and (_MARCA_DE_NOTA.search(texto)
                           or _CHAVE_NFE_AGRUPADA.search(texto)
                           or _CHAVE_COM_PALAVRA.search(texto)))


def tem_nf_anexada(files, textos: dict | None = None) -> bool:
    """Há nota fiscal ANEXADA no lançamento?

    O "NF" da descrição só pode aparecer quando existe uma nota: nem todo
    número de documento é nota fiscal (o da prefeitura, por exemplo, é só o
    número do documento). Vale como NF o anexo cujo rótulo (nome do arquivo +
    etiqueta do ERP, `_rotulo`) é de nota: "nota fiscal", NF, NFS, NF-e,
    NFS-e, DANFE, inclusive "NF 1234.pdf" e "nf1234".

    Rótulo de BOLETO ou de Recibo que cita "NF" ("boleto NF 5909") não é nota
    por isso: ali só conta uma marca forte no rótulo (nota fiscal, DANFE,
    NF-e/NFS-e) ou o TEXTO do anexo confirmando a nota (`_texto_confirma_nota`).
    O PDF "merge" (NF + boleto juntados) também vale pelo texto, qualquer que
    seja a etiqueta.

    Comprovante, contrato, medição e "PAGAR PARA" nunca contam, mesmo com "NF"
    no nome: o comprovante de pagamento de uma NF não é a NF (dono,
    01/10/2026)."""
    textos = textos or {}
    for f in files or ():
        rotulo = _rotulo(f)
        if _NAO_E_NOTA.search(rotulo):
            continue
        ambiguo = bool(_E_BOLETO.search(rotulo)
                       or re.search(r"recibo", f.get("tagName") or "", re.I))
        merge = bool(re.search(r"merge", f.get("filename") or "", re.I))
        if _ROTULO_NF_FORTE.search(rotulo):
            return True
        fraco = bool(_ROTULO_DE_NF.search(rotulo))
        if fraco and not ambiguo:
            return True
        if (((fraco and ambiguo) or merge)
                and _texto_confirma_nota(textos.get(f.get("downloadUrl") or "") or "")):
            return True
    return False


def tem_boleto(files) -> bool:
    return any(_E_BOLETO.search(_rotulo(f)) and not _NAO_E_BOLETO.search(_rotulo(f))
               for f in (files or ()))


def tipo_de_pagamento(item: dict, files=()) -> str:
    """Boleto ou Pix — e o BOLETO GANHA sempre que houver um anexado.

    `tradePayablePaymentMethod` não é confiável: um título com anexo
    `[Boleto] boleto oc 5909` vinha marcado como 'Pix' só porque o fornecedor
    tem chave no cadastro. Pagar por pix um título que veio com boleto é
    exatamente o erro que esta conferência existe para evitar.
    """
    if tem_boleto(files):
        return "Boleto"
    metodo = chave(item.get("tradePayablePaymentMethod"))
    if "pix" in metodo:
        return "Pix"
    if "boleto" in metodo:
        return "Boleto"
    if re.search(r"pix|chave", item.get("paidToBankAccount") or "", re.I):
        return "Pix"
    return (item.get("tradePayablePaymentMethod") or "Boleto").strip() or "Boleto"


def eh_pdf(f: dict) -> bool:
    # O ERP devolve extension COM ponto (".pdf"); comparar com "pdf" nunca bate.
    return ((f.get("extension") or "").strip().lstrip(".").lower() == "pdf"
            or (f.get("filename") or "").lower().endswith(".pdf"))


#: Nome de arquivo que COMEÇA pela sigla da nota ("NF 1234.pdf", "NF-1234",
#: "NFE 1234", "NFS 12"): é a nota, não um boleto de nome neutro. O
#: `_NAO_E_BOLETO` não pega "NF " solto, e por isso fica só aqui, na escolha
#: entre neutros — no `tem_boleto` mudaria "NF 5909 - boleto.pdf", que se
#: anuncia boleto e continua sendo um (re-revisão de dinheiro, 22/10/2026).
_NOME_COMECA_COM_NF = re.compile(r"\s*NFS?(?:E|[\s\-_.])", re.I)


def _pdfs_neutros(files) -> list:
    """Os PDFs que não se anunciam nem boleto nem outra coisa: podem ser o
    boleto (escaneado, nome só de número). Fora a nota pelo nome, o aviso
    "pagar para", o comprovante… (`_NAO_E_BOLETO`), a nota pela sigla no
    começo do nome e a autorização de pagamento (`eh_autorizacao`, pelo
    rótulo): com um deles contado como neutro, o boleto escaneado deixava de
    ser o ÚNICO e o título caía no Pix do cadastro, APTO e marcado na remessa
    — o boleto ficava em aberto (pagamento em dobro)."""
    return [f for f in _pdfs_sem_rotulo_de_outra_coisa(files)
            if not _NOME_COMECA_COM_NF.match(f.get("filename") or "")
            and not eh_autorizacao(f)]


def _pdfs_sem_rotulo_de_outra_coisa(files) -> list:
    """A régua antiga dos neutros: PDF que o `_NAO_E_BOLETO` não recusa."""
    return [f for f in files or ()
            if eh_pdf(f) and not _NAO_E_BOLETO.search(_rotulo(f))]


def escolher_pdf_do_boleto(files) -> dict | None:
    """O PDF do boleto. Nunca devolve a NF, mas não exige a palavra 'boleto':
    metade das faturas da concessionária vem com tagName nulo e nome só de
    número, e ficavam de fora."""
    explicitos = [f for f in files
                  if _E_BOLETO.search(_rotulo(f)) and not _NAO_E_BOLETO.search(_rotulo(f))]
    for f in explicitos:
        if eh_pdf(f):
            return f
    # Primeiro a régua estreita (sem a nota pela sigla nem a autorização): o
    # scan ao lado de "NF 1234.pdf" ou de "PAGAMENTO AUTORIZADO" é o único
    # candidato. Sem nenhum ali, a régua de sempre — o PDF único continua
    # sendo o do boleto, como antes (re-revisão de dinheiro, 22/10/2026).
    neutros = _pdfs_neutros(files)
    if not neutros:
        neutros = _pdfs_sem_rotulo_de_outra_coisa(files)
    if len(neutros) == 1:
        return neutros[0]
    return explicitos[0] if explicitos else None


#: Rótulos em que não mora boleto A PAGAR: o comprovante prova pagamento feito
#: (a linha que ele traz é de boleto JÁ PAGO, e pagá-la de novo é pagar em
#: dobro), o aviso "pagar para" manda pagar outra pessoa, e contrato, medição
#: e QR code são outra conversa. "Recibo" NÃO está aqui: em 10/09/2026 um
#: boleto veio junto da nota num PDF etiquetado "Recibo" — e todo boleto tem
#: um "Recibo do Pagador". Quem separa recibo de prova é o conteúdo.
_NAO_VARRER = re.compile(
    r"comprovante|contrato|medi[çc][ãa]o|qr\s*code|pagar\s*para", re.I)

#: O texto de quem JÁ PAGOU (`regras.PROVA_DE_PAGAMENTO`): o MESMO regex que o
#: `reembolso` usa para recusar comprovante renomeado como aviso. Duas cópias
#: discordariam sobre o que é prova de pagamento.
_PROVA_DE_PAGAMENTO = regras.PROVA_DE_PAGAMENTO

#: Marca FORTE de comprovante, para o PDF PRINCIPAL do boleto (dono,
#: 01/10/2026). O regex amplo acima pega "valor pago", "data do pagamento" e
#: "pagamento efetuado", que aparecem no histórico de fatura de concessionária
#: e em boleto comum: ali, recusar a linha seria falso alarme em massa. Só
#: estas frases dizem que o documento É o comprovante: "comprovante de
#: pagamento/transação", "autenticação ELETRÔNICA" (a "mecânica" está em todo boleto) e "pagamento
#: efetuado com sucesso". A varredura de anexo escondido segue com o amplo.
_COMPROVANTE_FORTE = re.compile(
    r"comprovante\s+de\s+(?:pagamento|transa|transfer)|pix\s+enviado|autentica[çc][aã]o\s+eletr|"
    r"pagamento\s+efetuado\s+com\s+sucesso", re.I)


#: Anexo que é IMAGEM: é assim que o QR Code do Pix costuma chegar — a guia do
#: cartório, o print da compra de marketplace.
_EXT_IMAGEM = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic")
_QR_OU_PIX = re.compile(r"qr\s*_?\s*code|\bqr\b|\bpix\b", re.I)


def _e_imagem(f: dict) -> bool:
    ext = (f.get("extension") or "").strip().lower()
    if ext and not ext.startswith("."):
        ext = "." + ext
    return (ext in _EXT_IMAGEM
            or (f.get("filename") or "").lower().endswith(_EXT_IMAGEM))


def anexo_para_pagar_a_mao(files, textos: dict | None = None) -> dict | None:
    """O anexo por onde se paga À MÃO um Pix que não tem chave.

    Há título que chega sem chave no cadastro, sem copia-e-cola na observação
    e com UMA coisa anexada: a imagem do QR Code do Pix (a guia do cartório, o
    print da compra de marketplace). Sem isto a linha caía em "sem forma de
    pagar" e ia para NÃO ENTRARAM — o boleto em imagem sempre ficou na
    planilha para alguém abrir e digitar, e o QR Code em imagem é o mesmo
    caso. Desde 08/10/2026 o QR é LIDO (`pix_do_qr`), e este é o plano B:
    vale quando a leitura não deu um código que pague o lançamento (QR
    ilegível, de outro valor, mais de um) — a linha não some, e diz em qual
    anexo está.

    Nunca o COMPROVANTE — pelo rótulo ou pelo texto de quem já pagou —,
    porque ele prova pagamento feito, e pagar por ele é pagar em dobro.
    Havendo mais de um, vai o que se anuncia QR/Pix, depois a imagem, depois
    qualquer outro. `None` quando não sobra nenhum."""
    textos = textos or {}
    candidatos = []
    for f in files or ():
        if re.search(r"comprovante", _rotulo(f), re.I):
            continue
        texto = textos.get(f.get("downloadUrl") or "") or ""
        if texto and _PROVA_DE_PAGAMENTO.search(texto):
            continue
        candidatos.append(f)
    if not candidatos:
        return None
    candidatos.sort(key=lambda f: 0 if _QR_OU_PIX.search(_rotulo(f))
                    else 1 if _e_imagem(f) else 2)
    return candidatos[0]


class PixDoQr(NamedTuple):
    """O Pix copia-e-cola que o QR Code de um anexo do título entrega.

    `codigo` vazio quer dizer que nenhum serve para pagar ESTE lançamento; aí
    `aviso` diz por quê, quando há o que dizer (QR de outro valor, mais de um
    QR sem como escolher). `sem_valor` marca o código que não traz o valor
    embutido — quem paga confere o valor na tela do banco."""
    codigo: str
    anexo: dict | None
    aviso: str
    sem_valor: bool = False


_SEM_PIX_DO_QR = PixDoQr("", None, "")


def pix_do_qr(files, textos: dict | None, qr_pix: dict | None,
              valor: float) -> PixDoQr:
    """O Pix lido do QR Code dos anexos que paga ESTE lançamento (dono,
    08/10/2026: "sempre ler o QR Code do Pix no boleto e trazer ele").

    `qr_pix` é `{downloadUrl: [copia-e-cola]}`, só com códigos que já
    passaram nas provas de forma do `qr_pix` (é Pix, o CRC fecha). Aqui se
    decide se o código é DESTE pagamento, e a régua é a do boleto:

    - **Nunca do que prova pagamento** — rótulo "Comprovante" ou texto de
      quem já pagou —, nem do aviso "PAGAR PARA": o QR de um comprovante é de
      pagamento feito, e o do aviso é da loja, não de quem se reembolsa.
    - **O valor manda.** Código com valor embutido (campo 54) só serve se for
      o do lançamento; de outro valor, não paga — vira aviso (é o caso do
      título pago em parte: o QR é do valor cheio).
    - **Sem valor embutido**, só quando é o ÚNICO código do título: QR
      dinâmico sem valor não se distingue de outro, e escolher entre dois é
      chutar para quem o dinheiro vai.
    """
    textos = textos or {}
    if not qr_pix:
        return _SEM_PIX_DO_QR
    achados: list[tuple[str, dict]] = []
    for f in files or ():
        url = f.get("downloadUrl") or ""
        codigos = qr_pix.get(url) or ()
        if not codigos:
            continue
        rotulo = _rotulo(f)
        if re.search(r"comprovante", rotulo, re.I) or _PAGAR_PARA.search(rotulo):
            continue
        texto = textos.get(url) or ""
        # As DUAS réguas de prova de pagamento: a ampla e a forte que o ramo
        # do boleto usa ("autenticação eletrônica", "comprovante de
        # transferência") — a 2ª via autenticada traz o QR do boleto JÁ PAGO.
        if texto and (_PROVA_DE_PAGAMENTO.search(texto)
                      or _COMPROVANTE_FORTE.search(texto)):
            continue
        for c in codigos:
            if qr_pix_mod.valido(c) and c not in (a for a, _ in achados):
                achados.append((c, f))
    if not achados:
        return _SEM_PIX_DO_QR
    iguais = [(c, f) for c, f in achados
              if qr_pix_mod.valor(c) is not None
              and abs(qr_pix_mod.valor(c) - float(valor or 0)) < 0.005]
    if len(iguais) == 1:
        return PixDoQr(iguais[0][0], iguais[0][1], "")
    if len(iguais) > 1:
        return PixDoQr("", iguais[0][1],
                       f"Há {len(iguais)} QR Codes Pix de {brl(valor)} nos anexos — "
                       "não dá para saber qual é deste lançamento")
    sem_valor = [(c, f) for c, f in achados if qr_pix_mod.valor(c) is None]
    if len(achados) == 1 and sem_valor:
        return PixDoQr(sem_valor[0][0], sem_valor[0][1], "", sem_valor=True)
    outros = sorted({brl(qr_pix_mod.valor(c)) for c, _ in achados
                     if qr_pix_mod.valor(c) is not None})
    if outros:
        return PixDoQr("", achados[0][1],
                       f"QR Code Pix do anexo é de {', '.join(outros)} e o lançamento "
                       f"é de {brl(valor)} — não usado")
    return PixDoQr("", achados[0][1],
                   f"Há {len(achados)} QR Codes Pix sem valor nos anexos — "
                   "não dá para saber qual é deste lançamento")


#: Quem recebe a guia da Prefeitura de Goiânia, como o ERP (favorecido) ou o
#: próprio QR (campo 59) o escrevem: "PREFEITURA DE GOIANIA", "GOIANIA
#: PREFEITURA MUNICIPAL…", "MUNICIPIO DE GOIANIA". "MUNICIPAL" solto não
#: basta: "MERCADO MUNICIPAL", "CÂMARA MUNICIPAL DE GOIÂNIA" e "INSTITUTO
#: MUNICIPAL…" não são a prefeitura (revisão de dinheiro, 08/10/2026). O TEXTO do anexo não
#: entra: a NFS-e de Goiânia traz "Prefeitura de Goiânia" no cabeçalho, e o
#: boleto de um prestador que veio junto da nota viraria guia da prefeitura.
_PREFEITURA = re.compile(r"\bPREFEITURA\b|\bPREF\b|\bMUNICIPIO\W+DE\W+GOIANIA\b")


def e_prefeitura_de_goiania(*nomes) -> bool:
    """Algum dos nomes é o da Prefeitura de Goiânia?"""
    for nome in nomes:
        n = util.sem_acento(str(nome or "")).upper()
        # Aparecida de Goiânia é OUTRO município, com outra prefeitura.
        n = re.sub(r"APARECIDA\W+DE\W+GOIANIA", " ", n)
        if "GOIANIA" in n and _PREFEITURA.search(n):
            return True
    return False


#: Palavras que todo nome de empresa tem e que não dizem QUEM é.
_PALAVRAS_GENERICAS = frozenset(
    "LTDA EIRELI ME EPP SA S/A CIA COMERCIO SERVICOS SERVICO INDUSTRIA "
    "DISTRIBUIDORA MATERIAIS CONSTRUCAO CONSTRUCOES BRASIL GOIANIA GOIAS "
    "DE DA DO DAS DOS E".split())


def _palavras_do_nome(nome) -> set:
    n = util.sem_acento(str(nome or "")).upper()
    return {p for p in re.findall(r"[A-Z0-9]{4,}", n) if p not in _PALAVRAS_GENERICAS}


def recebedor_confere(nome_no_qr, favorecido) -> bool:
    """O nome gravado no QR (campo 59, até 25 caracteres) é o do favorecido?
    Basta uma palavra própria em comum (o QR corta e abrevia o nome).

    Nome IGUAL confere sempre, mesmo curto: a régua de palavras ignora as de
    menos de 4 letras, e uma sigla ("ABC" no QR e no favorecido) saía
    "conferir quem recebe o QR" contra ela mesma (dono, 14/10/2026)."""
    iguais = [re.sub(r"[^A-Z0-9]", "", util.sem_acento(str(n or "")).upper())
              for n in (nome_no_qr, favorecido)]
    if iguais[0] and iguais[0] == iguais[1]:
        return True
    a, b = _palavras_do_nome(nome_no_qr), _palavras_do_nome(favorecido)
    return bool(a and b and (a & b or any(x.startswith(y) or y.startswith(x)
                                          for x in a for y in b)))


def _obs_pix_do_qr(do_qr: PixDoQr, valor, prefeitura: bool = False) -> str:
    nome = ((do_qr.anexo or {}).get("filename") or "").strip() or "sem nome"
    frase = (f"Prefeitura de Goiânia — pagar pelo Pix do QR Code da guia '{nome}'"
             if prefeitura else f"Pix pelo QR Code do anexo '{nome}'")
    if do_qr.sem_valor:
        frase += f" — o código não traz o valor: conferir {brl(valor)} na tela do banco"
    return frase


#: Texto de comprovante numa FOTO (o print do banco no WhatsApp): a régua
#: forte e mais o "comprovante de Pix" e a "transferência realizada". Não é o
#: `PROVA_DE_PAGAMENTO` amplo: "valor pago"/"data do pagamento" estão no
#: histórico de toda fatura de concessionária, e recusariam a própria conta.
_COMPROVANTE_NA_FOTO = re.compile(
    r"comprovante\s+d[eo]\s+(?:pagamento|transa|transf|pix)|"
    r"pix\s+(?:enviado|realizado|efetuado)|transfer[êe]ncia\s+(?:realizada|efetuada)|"
    r"pagamento\s+(?:efetuado|realizado)\s+com\s+sucesso", re.I)


def _e_comprovante(f: dict, textos: dict) -> bool:
    if re.search(r"comprovante", _rotulo(f), re.I):
        return True
    texto = textos.get(f.get("downloadUrl") or "") or ""
    return bool(_COMPROVANTE_FORTE.search(texto) or _COMPROVANTE_NA_FOTO.search(texto))


def foto_do_boleto(files, textos: dict | None = None) -> dict | None:
    """A FOTO por onde se paga à mão um boleto que não veio em PDF.

    Só imagem: a nota ou o orçamento em PDF não ganham este caminho. Nunca a
    que se anuncia contrato, medição, "pagar para" ou autorização. E falha
    FECHADA (revisão de dinheiro, 18/12/2026): havendo QUALQUER comprovante no
    título — pelo nome ou pelo texto de quem pagou —, nenhuma foto vale: o
    boleto mandado junto do comprovante no WhatsApp é de conta JÁ PAGA sem a
    baixa, e mandar pagar por ela é pagar em dobro. `None` quando não sobra
    nenhuma."""
    textos = textos or {}
    files = list(files or ())
    if any(_e_comprovante(f, textos) for f in files):
        return None
    for f in files:
        if (_e_imagem(f) and not _NAO_VARRER.search(_rotulo(f))
                and not eh_autorizacao(f, textos)):
            return f
    return None


def _obs_boleto_em_foto(f: dict) -> str:
    nome = (f.get("filename") or "").strip() or "sem nome"
    return (f"Boleto só em foto — abrir o anexo '{nome}' e pagar pela linha "
            "ou pelo QR Code dele, conferindo valor e vencimento")


def _obs_pagar_pelo_anexo(f: dict) -> str:
    nome = (f.get("filename") or "").strip() or "sem nome"
    if _QR_OU_PIX.search(_rotulo(f)) or _e_imagem(f):
        return f"Pix sem chave — pagar pelo QR Code do anexo '{nome}'"
    return (f"Pix sem chave — abrir o anexo '{nome}' e pagar pelo QR Code ou "
            "pelos dados que ele trouxer")


def _linhas_dos_anexos(files, textos: dict, valor: float, urls_ocr=(),
                       ignorar: str = "") -> list[tuple[str, dict]]:
    """Todas as linhas digitáveis VÁLIDAS (DV fechando) dos PDFs do título.

    Uma por linha distinta (pelos dígitos), com o anexo onde apareceu. Fica de
    fora o que prova pagamento — rótulo ou texto de comprovante — e o que não
    é lugar de boleto a pagar (`_NAO_VARRER`)."""
    achadas = []
    for f in files or ():
        url = f.get("downloadUrl") or ""
        if (not url or url == ignorar or not eh_pdf(f)
                or _NAO_VARRER.search(_rotulo(f))):
            continue
        texto = textos.get(url) or ""
        if not texto or _PROVA_DE_PAGAMENTO.search(texto):
            continue
        if url in urls_ocr:
            linha = ocr_boleto.achar_linha_digitavel(texto, valor)
            if linha:
                achadas.append((linha, f))
            continue
        for padrao in _LINHAS_DIGITAVEIS:
            for m in padrao.finditer(texto):
                linha = re.sub(r"\s+", " ", m.group(0)).strip()
                if ocr_boleto.valida(linha):
                    achadas.append((linha, f))
    distintas = {}
    for linha, f in achadas:
        distintas.setdefault(ocr_boleto.digitos(linha), (linha, f))
    return list(distintas.values())


def _desempatar_linhas(candidatas: list, valor: float,
                       vencimento: date | None) -> tuple[str, dict] | None:
    """A única linha que o valor do lançamento e, sobrando mais de uma, o
    vencimento dele apontam — ou None quando não decide com segurança."""
    if len(candidatas) > 1:
        candidatas = [c for c in candidatas if ocr_boleto.confere_valor(c[0], valor)]
        if len(candidatas) > 1 and vencimento:
            candidatas = [c for c in candidatas
                          if ocr_boleto.vencimento_da_linha(c[0]) == vencimento]
    return candidatas[0] if len(candidatas) == 1 else None


def linha_em_outro_anexo(files, textos: dict, valor: float, urls_ocr=(),
                         ignorar: str = "", vencimento: date | None = None
                         ) -> tuple[str, dict | None]:
    """A linha digitável de um boleto que não se anuncia como boleto.

    Há fornecedor que junta a NF (página 1) e o boleto (página 2) num PDF só,
    e o ERP o etiqueta "Nota Fiscal". `escolher_pdf_do_boleto` recusa o
    arquivo pelo RÓTULO — e tem de recusar, senão chutaria nota como boleto —,
    então a página 2 nunca era lida: a linha ia para NÃO ENTRARAM como "sem
    forma de pagar" e o título vencia sem ninguém ver (09 e 10/09/2026).

    Aqui quem decide é o CONTEÚDO, com a régua do OCR: só vale linha cujos
    dígitos verificadores fecham. Uma linha só é a resposta, mesmo com outro
    valor (a divergência é avisada adiante). Várias: fica a que tem o valor do
    lançamento e, se ainda sobrar mais de uma — parcelas iguais do mesmo
    título dividem os anexos —, a do vencimento dele. Devolve `(linha,
    anexo)`; linha vazia com anexo quer dizer "há boleto aí dentro, mas não dá
    para saber qual" — e quem chama não escolhe.
    """
    distintas = _linhas_dos_anexos(files, textos, valor, urls_ocr, ignorar)
    if not distintas:
        return "", None
    escolhida = _desempatar_linhas(distintas, valor, vencimento)
    return escolhida if escolhida else ("", distintas[0][1])


# --------------------------------------------------------------------------
# Chave Pix e linha digitável
# --------------------------------------------------------------------------
_PADROES_PIX = (
    re.compile(r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}"),                       # CNPJ
    re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"),                          # CPF
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),                                  # e-mail
    re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I),
    re.compile(r"(?:\+?55\s*)?\(?\d{2}\)?\s*9?\d{4}[- ]?\d{4}"),              # celular
)
_PREFIXO_PIX = re.compile(
    r"^\s*(chave|pix|cnpj|cpf|celular|telefone|e-?mail|aleat\w*)\b[\s:.\-]*", re.I)


def parece_chave_pix(s: str) -> bool:
    """Chave Pix tem dígito ou '@'. 'VER COMENTÁRIO DA SOLICITAÇÃO' não é chave."""
    return bool(s) and bool(re.search(r"[\d@]", s))


def chave_pix_por_padrao(texto: str) -> str:
    """A primeira coisa com CARA de chave Pix no texto, ou "".

    Separada de `extrair_chave_pix` porque esta admite não achar nada. A
    outra, quando não acha padrão, devolve o texto limpo — útil para o campo
    do cadastro, perigoso para varrer um documento inteiro.
    """
    for padrao in _PADROES_PIX:
        m = padrao.search(texto or "")
        if m:
            return m.group(0).strip()
    return ""


def chave_unica_da_observacao(texto: str) -> str:
    """A chave Pix da observação — só quando há UMA, e com tipo conhecido.

    Para o título sem boleto que paga pela observação (dono, 14/10/2026). A
    revisão de dinheiro provou os dois jeitos de errar com a régua solta:
    `chave_pix_do_comentario` devolve o texto livre quando não acha padrão
    ("PIX SOMENTE APOS ENTREGA" virava chave), e `chave_pix_por_padrao` testa
    os padrões em ordem, não por posição — com duas chaves na observação ("PAGAR
    PARA FULANO PIX <cpf> / PAGAR PARA EMPRESA PIX <cnpj>") as duas parcelas
    pagavam o CNPJ. Aqui: todas as ocorrências de todos os padrões, sem as que
    estão dentro de outra (o celular dentro do CPF), sem repetição; uma só, e
    `regras.tipo_de_chave_pix` sabendo o tipo dela — senão, ""."""
    texto = texto or ""
    achados = []
    for padrao in _PADROES_PIX:
        achados += [(m.start(), m.end(), m.group(0).strip())
                    for m in padrao.finditer(texto)]
    soltos = [a for a in achados
              if not any(b is not a and b[0] <= a[0] and a[1] <= b[1]
                         and (b[1] - b[0]) > (a[1] - a[0]) for b in achados)]
    distintas = {re.sub(r"\W", "", c).lower(): c for _, _, c in soltos}
    if len(distintas) != 1:
        return ""
    chave = next(iter(distintas.values()))
    return chave if regras.tipo_de_chave_pix(chave) else ""


def extrair_chave_pix(texto: str) -> str:
    """Devolve só a chave, sem o 'PIX CNPJ:' na frente."""
    achado = chave_pix_por_padrao(texto)
    if achado:
        return achado
    limpo = texto or ""
    for _ in range(4):                       # 'CHAVE PIX CELULAR :' empilha prefixos
        novo = _PREFIXO_PIX.sub("", limpo)
        if novo == limpo:
            break
        limpo = novo
    return limpo.strip()


#: O MESMO regex que classifica a chave (`regras.PIX_COPIA_COLA`). Duas
#: cópias discordariam sobre o que é um copia-e-cola, e uma delas mandaria
#: o BR Code inteiro para o campo de chave.
_PIX_COPIA_COLA = regras.PIX_COPIA_COLA


def chave_pix_do_comentario(comentario: str) -> str:
    """A observação do lançamento às vezes É a forma de pagar, não um recado."""
    if not comentario:
        return ""
    m = _PIX_COPIA_COLA.search(re.sub(r"\s+", "", comentario))
    if m:
        return m.group(0)
    if re.search(r"\b(pix|chave)\b", comentario, re.I):
        achado = extrair_chave_pix(comentario)
        if achado and achado != comentario.strip():
            return achado
    return ""


_LINHAS_DIGITAVEIS = (
    re.compile(r"\d{5}\.?\d{5}\s+\d{5}\.?\d{6}\s+\d{5}\.?\d{6}\s+\d\s+\d{14}"),
    re.compile(r"\d{11,12}[- ]\d\s+\d{11,12}[- ]\d\s+\d{11,12}[- ]\d\s+\d{11,12}[- ]\d"),
    re.compile(r"\b\d{47,48}\b"),
)


def extrair_linha_digitavel(texto: str) -> str:
    for padrao in _LINHAS_DIGITAVEIS:
        m = padrao.search(texto or "")
        if m:
            return re.sub(r"\s+", " ", m.group(0)).strip()
    return ""


def texto_de_pdf(dados: bytes) -> str:
    if not (pdfplumber and dados):
        return ""
    try:
        with pdfplumber.open(io.BytesIO(dados)) as pdf:
            return "\n".join((pg.extract_text() or "") for pg in pdf.pages)
    except Exception:
        return ""


# --------------------------------------------------------------------------
# Reembolso ("PAGAR PARA <nome>")
# --------------------------------------------------------------------------
def classificar_anexos(files) -> str:
    if not files:
        return "SEM_ANEXO"
    s = " | ".join(chave(_rotulo(f)) for f in files)
    # "Pagar para" ANTES de "autorizado": o aviso diz QUEM recebe, e a
    # autorização só autoriza. Na ordem inversa, o título com os dois anexos
    # saía "APTO (autorizado)" com a chave do FORNECEDOR — marcado na remessa
    # — e o reembolso da pessoa nunca era lido. E antes de NF, pelo mesmo
    # motivo: reembolso manda.
    if re.search(r"pagar\s*_?\s*para", s):
        return "PAGAR_PARA"
    if "autorizado" in s:
        return "AUTORIZADO"
    if re.search(r"nfe|danfe|nota fiscal", s):
        return "NF"
    if re.search(r"boleto|blt", s):
        return "BOLETO"
    if "recibo" in s:
        return "RECIBO"
    return "OUTRO"


#: "PAGAMENTO AUTORIZADO - <nome>": a autorização de pagar, não um boleto
#: (dono, 22/10/2026). O PDF era o único "neutro" do título e virava "Boleto
#: em imagem — preencher manual", com o Pix nos Dados Bancários do próprio
#: lançamento. Só a frase inteira "pagamento autorizado" (sem acento nem
#: caixa, com espaço ou "_" no meio): "autoriza" solto pegava "OC 5909
#: AUTORIZADA" e "AUTORIZAÇÃO DE FORNECIMENTO", que são documento de compra,
#: e a linha nascia MARCADA na remessa (revisão de dinheiro, 22/10/2026).
_PAGAMENTO_AUTORIZADO = re.compile(r"pagamento[\s_\-]*autorizado")


def _diz_pagamento_autorizado(texto: str) -> bool:
    return bool(_PAGAMENTO_AUTORIZADO.search(chave(texto)))


def _lido_com_certeza(f: dict, textos: dict, urls_ocr=()) -> bool:
    """O anexo foi lido de um jeito que permite dizer "não há boleto aqui".

    Imagem nunca (o boleto escaneado em foto); PDF só com a camada de texto
    dele — sem texto, ou lido só pelo OCR, a linha digitável pode estar lá
    sem ter fechado. Outro formato (planilha, xml) não carrega boleto."""
    if _e_imagem(f):
        return False
    if not eh_pdf(f):
        return True
    url = f.get("downloadUrl") or ""
    return bool((textos.get(url) or "").strip()) and url not in urls_ocr


def _neutros_nao_lidos(files, textos: dict, urls_ocr=()) -> list:
    """Os PDFs que podem esconder boleto e NÃO foram lidos com certeza
    (`_lido_com_certeza`): sem eles lidos, não dá para dizer "não há boleto".
    Conta a nota pela sigla no nome (NF e boleto num PDF só é prática comum);
    só a autorização de pagamento fica de fora."""
    return [f for f in _pdfs_sem_rotulo_de_outra_coisa(files)
            if not eh_autorizacao(f)
            and not _lido_com_certeza(f, textos, urls_ocr)]


def eh_autorizacao(f: dict, textos: dict | None = None) -> bool:
    """O anexo é uma AUTORIZAÇÃO de pagamento, pelo nome ou pelo texto.

    Nunca o que se anuncia boleto, nota, comprovante ou aviso "PAGAR PARA"
    (rótulo), nem texto de quem já pagou: "pagamento autorizado" num
    comprovante é o banco dizendo que pagou."""
    rotulo = _rotulo(f)
    if _E_BOLETO.search(rotulo) or _NAO_E_BOLETO.search(rotulo):
        return False
    if _diz_pagamento_autorizado(rotulo):
        return True
    if _e_imagem(f):
        # Foto só autoriza pelo NOME. Desde 26/11/2026 a foto tem texto de
        # OCR, e o boleto físico carimbado "PAGAMENTO AUTORIZADO" viraria
        # autorização, sairia dos "outros" e pagaria Pix com o boleto em
        # aberto (revisão de dinheiro).
        return False
    texto = (textos or {}).get(f.get("downloadUrl") or "") or ""
    return bool(_diz_pagamento_autorizado(texto)
                and not _PROVA_DE_PAGAMENTO.search(texto))


#: Quem assinou a autorização: "autorizado por FULANA" no texto do papel
#: "PAGAMENTO AUTORIZADO" e o nome depois do traço no arquivo
#: ("PAGAMENTO AUTORIZADO - FULANA"). Pedido do dono de 27/11/2026: a linha
#: com essa autorização vira "Pode pagar (autorizado por …)".
_AUTORIZADO_POR = re.compile(r"autorizad[oa]\s+p(?:or|ela|elo)\s+([^\n\r]+)", re.I)
_AUTORIZADO_NO_NOME = re.compile(r"pagamento[\s_]*autorizado\s*[-–—_:]+\s*(.+)$", re.I)


def _nome_de_quem_autorizou(t: str) -> str:
    t = re.sub(r"\.(pdf|jpe?g|png)$", "", str(t or "").strip(), flags=re.I)
    t = re.sub(r"[\s_]+", " ", t).strip(" -–—:.,")
    return t[:60]


def quem_autorizou(files, textos: dict | None = None) -> list[str]:
    """Os nomes de quem autorizou, dos anexos que são autorização
    (`eh_autorizacao`), sem repetir. Vazio quando não há autorização ou ela
    não diz quem."""
    nomes, vistos = [], set()
    for f in files or ():
        if not eh_autorizacao(f, textos):
            continue
        achados = _AUTORIZADO_POR.findall((textos or {}).get(f.get("downloadUrl") or "") or "")
        m = _AUTORIZADO_NO_NOME.search(_rotulo(f))
        if m:
            achados.append(m.group(1))
        for a in achados:
            n = _nome_de_quem_autorizou(a)
            if n and chave(n) not in vistos:
                vistos.add(chave(n))
                nomes.append(n)
    return nomes


def so_autorizacao(files, textos: dict | None = None) -> bool:
    """Todos os anexos da linha são autorização de pagamento. Com outro anexo
    ao lado (o recibo, um papel mandando parte a outra pessoa), quem decide é
    a conferência dele, não a autorização (dono, 27/11/2026)."""
    files = list(files or ())
    return bool(files) and all(eh_autorizacao(f, textos) for f in files)


def chave_dos_dados_bancarios(pago_para: str) -> str:
    """A chave Pix dos Dados Bancários do lançamento (`paidToBankAccount`),
    só quando ela é inequívoca — senão "".

    UMA chave só no texto (`chave_unica_da_observacao`: com CPF e CNPJ juntos
    a ordem dos padrões escolhia o CNPJ), tipo conhecido e, sendo CPF/CNPJ,
    dígito verificador fechando (`_chave_confiavel`). Dados de TED (banco,
    agência, conta, titular) sem a palavra Pix/chave não são chave: o
    "CPF/CNPJ do titular" é a identificação da conta, não um Pix (revisão de
    dinheiro de 22/10/2026, A6)."""
    if not pago_para or not regras.tipo_de_chave_pix(pago_para):
        return ""
    if _DADOS_DE_TED.search(pago_para) and not _DECLARA_PIX.search(pago_para):
        return ""
    achado = chave_unica_da_observacao(pago_para)
    if not achado:
        return ""
    if not _chave_confiavel(achado) and not _celular_declarado(pago_para, achado):
        return ""
    digitos = re.sub(r"\D", "", achado)
    tipos = {regras.tipo_de_chave_pix(pago_para), regras.tipo_de_chave_pix(achado)}
    if (tipos & {regras.CHAVE_CPF, regras.CHAVE_CNPJ}
            and not regras.documento_valido(digitos)):
        return ""
    return achado


def _celular_declarado(texto: str, achado: str) -> bool:
    """Onze dígitos crus que o PRÓPRIO texto do cadastro declara celular
    ("PIX CELULAR: 6290000000X") e que têm forma de celular (DDD + 9).

    O `_chave_confiavel` foi escrito para a chave lida de FOTO por OCR, onde
    onze dígitos crus são a ambiguidade CPF × celular. Nos Dados Bancários do
    lançamento o texto foi digitado e o tipo vem escrito, que é exatamente de
    onde o `tipo_de_chave_pix` o tira; o QR do HTML já paga essa chave como
    celular (dono, 27/11/2026: autorizações ficavam "Não li" só por isso)."""
    d = re.sub(r"\D", "", achado or "")
    return (len(d) == 11 and regras.parece_celular(d)
            and regras.tipo_de_chave_pix(texto) == regras.CHAVE_TELEFONE
            and re.search(r"\b(?:celular|cel|telefone|fone|tel)\b", texto or "", re.I) is not None)


_DADOS_DE_TED = re.compile(
    r"\b(?:ted|doc|ag[eê]ncia|ag|conta|c/c|cc|banco|titular)\b", re.I)
_DECLARA_PIX = re.compile(r"\b(?:pix|chave)\b", re.I)


def _sem_boleto(files, textos: dict, valor, urls_ocr=()) -> bool:
    """Nenhum anexo se anuncia boleto e nenhum traz linha digitável válida."""
    return not tem_boleto(files) and not _linhas_dos_anexos(files, textos, valor,
                                                            urls_ocr)


def nome_do_reembolso(files) -> str:
    """Quem o aviso manda pagar. Mora no `reembolso`, que é quem decide.

    Fica aqui como apelido porque metade do módulo já o chamava por este
    nome; duas implementações do mesmo nome é que não podem existir — o nome
    lido aqui e o nome declarado no segmento B têm de ser o mesmo nome.
    """
    return reembolso.nome_do_aviso(files)


def pix_do_reembolso(files, item: dict, mapa: dict) -> str:
    """A chave Pix da PESSOA do aviso — nunca a do cadastro do fornecedor."""
    alvo = nome_do_reembolso(files) + " " + chave(item.get("documentNumber"))
    for nome, pix in sorted(mapa.items(), key=lambda kv: -len(kv[0])):
        if chave(nome) in alvo:
            return pix
    return ""


#: Uma definição só do que é um aviso de reembolso, no módulo que decide
#: quem recebe. O `pagamentos_frame` a usa por este nome para escolher qual
#: FOTO vale baixar e passar por OCR.
_PAGAR_PARA = reembolso.PAGAR_PARA


def chave_pix_do_aviso(files, textos: dict, urls_ocr=()) -> str:
    """O número escrito DENTRO do aviso "PAGAR PARA", logo abaixo do nome.

    Quem monta o aviso já escreve ali o CPF ou o celular de quem recebe. O
    relatório só sabia consultar o `pix_reembolso.json`, que depende de
    alguém ter cadastrado a pessoa antes — então reembolso de gente nova
    chegava sempre como "chave não cadastrada; abrir o aviso".

    A busca fica na JANELA logo após o "pagar para": documento de reembolso
    costuma trazer também o CNPJ da empresa e o valor, e varrer o texto
    inteiro pegaria o primeiro número parecido, não o certo.

    A janela é recortada pelo `reembolso`, e não aqui, porque ela tem DOIS
    leitores: a chave (esta função) e o documento de quem recebe. Fossem dois
    recortes, bastaria um mudar de tamanho para os dois passarem a falar de
    pedaços diferentes do mesmo papel.

    `urls_ocr` (os anexos lidos por OCR) segue para a janela: sem a frase no
    texto, papel de OCR não entrega chave (`reembolso.janelas_do_aviso`).
    """
    for janela in reembolso.janelas_do_aviso(files, textos, urls_ocr):
        achado = chave_pix_por_padrao(janela)
        if achado and _chave_confiavel(achado):
            return achado
    return ""


def _chave_confiavel(chave: str) -> bool:
    """A chave lida do aviso resiste a um erro de OCR?

    O aviso é uma FOTO, e aqui vale a mesma desconfiança que o `ocr_boleto`
    já aplica à linha digitável: um dígito trocado manda o dinheiro para
    outra pessoa, sem erro na tela e sem volta. A diferença é que a linha
    digitável se defende sozinha (tem DV e codifica o valor) e a chave Pix
    não — então quem tem DV é conferido, e o que não tem passa como está.

    - 14 dígitos: só entra CNPJ que fecha;
    - 11 dígitos: CPF que fecha entra; não fechando, só entra se o texto
      estiver ESCRITO como telefone (parênteses, espaço ou +55). Onze dígitos
      crus que não fecham são a ambiguidade de sempre — CPF e celular têm os
      dois onze —, e aqui ela também não se resolve por chute: sem certeza, a
      linha volta a ser "chave não cadastrada; abrir o aviso";
    - e-mail, chave aleatória e o resto passam: não há o que conferir.
    """
    digitos = re.sub(r"\D", "", chave or "")
    if len(digitos) == 14:
        return bool(regras.documento_valido(digitos))
    if len(digitos) == 11:
        if regras.documento_valido(digitos):
            return True
        return bool(re.search(r"[()]|\+\s*55|\d\s+\d", chave or ""))
    return True


def mesma_chave(a: str, b: str) -> bool:
    """Duas grafias da mesma chave? '111.222.333-44' e 'Fulano 11122233344'.

    Igualdade (normalizada), e não "um contém o outro": "x1" e "x12" não são a
    mesma chave, nem um e-mail com dígito e um CPF que o contém (dono,
    01/10/2026). Chave numérica compara os dígitos; com letra, o texto."""
    ka, kb = extrair_chave_pix(a or ""), extrair_chave_pix(b or "")
    if not re.search(r"[A-Za-z@]", ka + kb):
        da, db = re.sub(r"\D", "", ka), re.sub(r"\D", "", kb)
        if da and db:
            if da == db:
                return True
            # só o prefixo de país (55) do celular é tolerado
            curto, longo = sorted((da, db), key=len)
            return len(curto) in (10, 11) and longo == "55" + curto
    return chave(ka) == chave(kb)


# --------------------------------------------------------------------------
# Descrição
# --------------------------------------------------------------------------
_OC_NO_NOME = re.compile(
    r"\b(?:oc|ordem\s+de\s+compra)\s*[:\-–]?\s*n?[ºo°]?\s*(\d{2,7})\b", re.I)
_DOC_NO_NOME = re.compile(r"\bN[ºo°F]\s*[:\-]?\s*(\d{2,10})\b", re.I)
_REEMBOLSO = re.compile(r"REEMBOLSO", re.I)

_UTILIDADES = re.compile(
    r"sanesc|saneago|equatorial|enel|celg|cemig|copasa|caesb|energisa|"
    r"neoenergia|light|sabesp|corsan|compesa|cagece|embasa", re.I)
#: 5 dígitos é a Sanesc ("UC 12345", o "Cadastro 000012345" do boletim); até
#: 24/11/2026 a regra pedia 6+ e toda linha da Sanesc saía "UC ?" (NÃO LI).
_UC = re.compile(r"\bUC\s*[:\-]?\s*(\d{5,15})\b", re.I)
#: Abaixo disto a UC é curta demais para ser procurada na sopa de dígitos do
#: anexo (5 dígitos aparecem por acaso em CEP, lote, protocolo): tem de vir
#: depois de um rótulo de cadastro e SOZINHA, com no máximo zeros à esquerda.
_UC_LONGA = 10
_ROTULO_UC = r"(?:cadastro|matr[ií]cula|inscri\S*|\bUC)\W{0,20}"


def eh_utilidade(item: dict) -> bool:
    return bool(_UTILIDADES.search(sem_acento(item.get("paidTo") or "")))


def unidade_consumidora(item: dict) -> str:
    m = _UC.search(item.get("description") or "")
    return m.group(1) if m else ""


def comentario_do(overview) -> str:
    return ((overview or {}).get("comment") or "").strip()


_SO_A_LINHA = re.compile(r"^\s*linha\s+digit[aá]vel\s*:?\s*([\d\s.\-]+)$", re.I)


def observacao_relevante(coment: str, linha: str) -> str:
    """A observação, ou "" quando ela só repete a linha digitável que o
    próprio documento já traz (o robô da água e energia escreve
    "Linha digitavel: ..." em todo lançamento): mostrá-la em vermelho em
    toda linha ensinava a não ler a coluna. Linha diferente ou qualquer
    texto a mais continua aparecendo."""
    coment = (coment or "").strip()
    m = _SO_A_LINHA.match(coment)
    if m and linha and re.sub(r"\D", "", m.group(1)) == re.sub(r"\D", "", linha):
        return ""
    return coment


def achar_oc(item: dict, files, comentario: str = "", overview=None) -> str:
    """A fonte boa é `overview.purchaseOrder.number`; o resto é rede de
    segurança para quando o detalhe não carregar. Não exige
    `hasPurchaseOrder`: a flag às vezes vem falsa em título que tem OC."""
    numero = ((overview or {}).get("purchaseOrder") or {}).get("number")
    if numero:
        return str(numero).strip()
    for texto in [f.get("filename") or "" for f in files] + \
                 [item.get("description") or "", comentario]:
        m = _OC_NO_NOME.search(texto)
        if m:
            return m.group(1)
    return ""


def achar_doc(item: dict, files, overview=None) -> str:
    """O número da nota: o campo do lançamento, o nome do anexo, o detalhe.

    "REEMBOLSO FULANO" no campo do documento não é número de nota — é quem
    preencheu avisando que não há nota. O filtro vale para os DOIS campos de
    texto livre: enquanto só o do lançamento o tinha, o do detalhe (que traz
    o mesmo texto) devolvia a frase inteira, a descrição saía "NF REEMBOLSO
    FULANO" e a conferência procurava uma nota que não existe. O nome do
    anexo não precisa do filtro: dali só se tiram DÍGITOS, e o número ao lado
    de "NF" num arquivo de reembolso é a nota da compra reembolsada.
    Quem precisa saber que o documento DECLARA reembolso pergunta a
    `documento_declara_reembolso`."""
    doc = (item.get("documentNumber") or "").strip()
    if doc and not _REEMBOLSO.search(doc):
        return doc
    for f in files:
        m = _DOC_NO_NOME.search(f.get("filename") or "")
        if m:
            return m.group(1)
    doc = str((overview or {}).get("documentNumber") or "").strip()
    return "" if _REEMBOLSO.search(doc) else doc


def documento_declara_reembolso(item: dict, overview=None) -> bool:
    """O campo do documento (no lançamento ou no detalhe) diz "REEMBOLSO"?

    Não é número de nota, mas é compra documentada: quem lançou avisou que
    a despesa foi paga por alguém e será reembolsada. Até 14/09/2026 isso
    entrava pela porta errada — o `achar_doc` devolvia a frase como NF — e
    era o que deixava o título sem boleto ser pago pela chave do cadastro."""
    return any(_REEMBOLSO.search(str(d or "")) for d in
               (item.get("documentNumber"), (overview or {}).get("documentNumber")))


def quem_o_documento_diz_reembolsar(item: dict, overview=None) -> str:
    """O nome escrito depois de "REEMBOLSO" no campo do documento, ou "".

    É o único lugar em que o lançamento sem aviso "PAGAR PARA" diz de quem é
    o dinheiro, e ele sumiu da descrição quando a frase deixou de sair como
    NF — por isso volta pela Obs (`montar_registros`)."""
    for doc in (item.get("documentNumber"), (overview or {}).get("documentNumber")):
        m = re.search(r"REEMBOLS\w*[\s:\-–—]*(.*)", str(doc or ""), re.I)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip(" -–—:")
    return ""


#: "REEMBOLSAR JOÃO - PIX …", "PAGAR PARA FULANA PIX: …": o nome vai até a
#: palavra PIX/CHAVE, um separador ou o fim da linha.
_MANDA_PAGAR = re.compile(
    r"\b(?:REEMBOLSAR|PAGAR\s+PARA)\s+(.+?)\s*(?:[-–—:]|\bPIX\b|\bCHAVE\b|$)",
    re.I | re.M)


#: Verbo que transforma a chave escrita na observação numa ORDEM de pagar
#: (dono, 11/12/2026: "tem que ler a observação SEMPRE … 'pagar via pix',
#: 'reembolsar xxx' … essa informação tem que sobrepor a forma de pagar do
#: cadastro"). Só verbo e o substantivo "reembolso": "pagamento dia 15",
#: "pgto" e "devolução" aparecem em observação que só CITA um contato
#: (revisão de dinheiro, 11/12/2026).
_ORDEM_DE_PAGAR = re.compile(
    r"\b(?:reembols\w*|ressarcir|ressarça|pagar|pague|transferir|transfira|"
    r"depositar|deposite|devolver|devolva)\b", re.I)

#: A chave tem de vir logo depois de "PIX", "CHAVE" ou do verbo — não solta
#: no texto: até 25 caracteres entre os dois, sem ponto, vírgula ou
#: ponto e vírgula no meio ("Pagar via pix; dúvidas <e-mail>" não é ordem).
_ANTES_DA_CHAVE = re.compile(
    r"(?:\bpix\b|\bchave\b|\breembols\w*|\bpagar\s+para\b|\btransferir\s+para\b|"
    r"\bdepositar\s+para\b|\bdevolver\s+para\b)[^;.,\n]{0,25}$", re.I)

#: Pagamento JÁ feito, ou ordem negada: a observação registra, não manda.
_JA_FEITO_OU_NEGADO = re.compile(
    r"\b(?:pago|paga|pagos|feito|feita|realizad\w*|efetuad\w*|enviado|"
    r"j[aá]\s+(?:pag|transfer|deposit|reembols)\w*|n[aã]o\s+(?:pag|transfer|deposit|reembols)\w*)\b",
    re.I)

#: "Pagar via Pix" sem chave escrita: a forma de pagar é Pix, pela chave do
#: cadastro, mesmo com o título lançado como boleto.
_PAGAR_VIA_PIX = re.compile(
    r"\b(?:pagar|pague)\s+(?:via|por|pelo|no|em|com)\s+pix\b", re.I)

#: Pagar só PARTE a alguém ("PAGAR 8.000,00 PARA X / A DIFERENÇA AO Y"): a
#: chave não leva o título inteiro.
_SO_UMA_PARTE = re.compile(
    r"(?:\b(?:diferen[cç]a|restante|resto|saldo|parte|metade|parcela)\b|%)", re.I)
#: Valor escrito, com ou sem centavos: "8.000,00", "R$ 8.000", "8000 reais".
_VALOR_ESCRITO = re.compile(
    r"R\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d{2})?(?![\d.,])|\d+(?:,\d{2})?(?![\d.,]))"
    r"|(?<![\d.,])(\d{1,3}(?:\.\d{3})*,\d{2})(?![\d,])"
    r"|(?<![\d.,])(\d{1,3}(?:\.\d{3})*|\d+)\s*reais\b", re.I)
#: Telefone só vale declarado: onze dígitos crus com DV de CPF errado parecem
#: celular, e o QR sairia para o telefone de outra pessoa.
_TELEFONE_DECLARADO = re.compile(r"\b(?:cel\w*|telefone|fone|whats\w*|zap)\b|\+55|\(\d{2}\)",
                                 re.I)


def _valores_escritos(texto: str) -> list[Decimal]:
    saida = []
    for grupos in _VALOR_ESCRITO.findall(texto or ""):
        v = next(g for g in grupos if g)
        saida.append(Decimal(v.replace(".", "").replace(",", ".")))
    return saida


def ordem_da_observacao(comentario, valor) -> str:
    """A chave Pix que a observação MANDA pagar, ou "".

    Pedido do dono de 11/12/2026, depois de um reembolso ficar 5 dias sem
    pagar: o título era de uma concessionária, lançado como boleto, e a
    observação dizia "Reembolso Pix <cpf> - <pessoa>". O app só usava a chave
    da observação em título com NF/OC, e a linha caiu em "sem forma de pagar".
    A observação manda: havendo verbo de pagar/reembolsar e UMA chave de tipo
    conhecido (`chave_unica_da_observacao`, CPF/CNPJ com DV fechando) logo
    depois de "PIX"/"CHAVE"/do verbo, a chave é a forma de pagar, por cima do
    boleto e do cadastro.

    Falha fechada (a linha continua como antes, à mão): pagamento já feito ou
    negado ("pago", "efetuado", "não pagar"); valor escrito diferente do da
    linha; "diferença/resto/parte/%" — a ordem é de pagar só parte a essa
    pessoa, e a chave levaria o título inteiro; telefone sem ser declarado."""
    t = str(comentario or "")
    if not t.strip() or not _ORDEM_DE_PAGAR.search(t) or _JA_FEITO_OU_NEGADO.search(t):
        return ""
    chave = chave_unica_da_observacao(t)
    if not chave:
        return ""
    i = t.find(chave)
    if i < 0 or not _ANTES_DA_CHAVE.search(t[:i]):
        return ""
    tipo = regras.tipo_de_chave_pix(chave)
    if tipo in (regras.CHAVE_CPF, regras.CHAVE_CNPJ) and not regras.documento_valido(chave):
        return ""
    if tipo == regras.CHAVE_TELEFONE and not _TELEFONE_DECLARADO.search(t):
        return ""
    if _SO_UMA_PARTE.search(t):
        return ""
    try:
        v = Decimal(str(valor)).quantize(Decimal("0.01"))
    except Exception:
        return ""
    if any(abs(x - v) >= Decimal("0.01") for x in _valores_escritos(t)):
        return ""
    return chave


def observacao_manda_pix_do_cadastro(comentario) -> bool:
    """"Pagar via Pix" sem chave escrita (dono, 11/12/2026): Pix pela chave do
    cadastro, mesmo com o título lançado como boleto. Nunca quando a frase
    registra pagamento feito ou nega ("pagamento via pix efetuado", "NÃO
    pagar via pix")."""
    t = str(comentario or "")
    return (bool(_PAGAR_VIA_PIX.search(t)) and not _JA_FEITO_OU_NEGADO.search(t)
            and not _SO_UMA_PARTE.search(t) and not chave_unica_da_observacao(t))


def nome_da_ordem(comentario, chave: str) -> str:
    """Quem recebe, como a observação escreve: "REEMBOLSAR X" / "PAGAR PARA X",
    ou o nome logo depois da chave ("Reembolso Pix <cpf> - Fulano de Tal")."""
    quem = quem_a_observacao_manda_pagar(comentario)
    if quem:
        return quem
    t = str(comentario or "")
    i = t.find(chave)
    if i < 0:
        return ""
    m = re.match(r"[\s\-–—:,/]*([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'. ]{2,80})", t[i + len(chave):])
    return re.sub(r"\s+", " ", m.group(1)).strip(" .") if m else ""


def quem_a_observacao_manda_pagar(comentario) -> str:
    """O nome depois de "REEMBOLSAR" ou "PAGAR PARA" na observação, ou "".

    É o terceiro lugar onde um reembolso diz para quem vai (depois do aviso
    "PAGAR PARA" anexado e do "REEMBOLSO X" no documento): o título
    desmembrado em dois destinos leva o destino na observação. Serve à
    pergunta do HTML (`html_pagamentos.tirar_reembolsos`), não à forma de
    pagar."""
    m = _MANDA_PAGAR.search(str(comentario or ""))
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def centro_de_custo(item: dict) -> str:
    """O centro de custo, uma vez só.

    Lançamento rateado repete o MESMO imóvel em cada parcela do rateio, e a
    descrição saía com o endereço duplicado ("TB 21 QD 51 LT 38 | TB 21 QD 51
    LT 38 NF 61106"). Rateio entre imóveis DIFERENTES continua mostrando os
    dois — é informação, não repetição."""
    nomes = [(c.get("workName") or "").strip()
             for c in (item.get("costCentreDetails") or []) if c]
    return " | ".join(dict.fromkeys(n for n in nomes if n))


def partes_da_descricao(item: dict, files, comentario: str = "",
                        overview=None) -> tuple[str, str, str]:
    """(centro de custo, nº da nota, nº da OC) — as peças da descrição.

    Existe separada da `monta_descricao` porque a descrição tem DOIS leitores
    que a querem de formas diferentes: a planilha e a remessa leem a frase
    montada, e o HTML dos pagamentos monta outra, limpa e curta, para colar no
    campo de descrição do banco. As duas saem destas mesmas peças; ajustar
    "documento é a OC" em dois lugares seria o começo de duas respostas."""
    cc = centro_de_custo(item)
    doc = achar_doc(item, files, overview)
    oc = achar_oc(item, files, comentario, overview)

    # "OC5928" no campo Número do documento não é número de nota. Sem isto a
    # planilha anunciava o mesmo número duas vezes ("NF 5928 OC 5928") e a
    # conferência de NF procurava uma nota que não existe.
    if doc and regras.documento_e_a_oc(doc, oc):
        oc = oc or regras.oc_no_documento(doc) or re.sub(r"\D", "", doc)
        doc = ""
    return cc, doc, oc


def partes_no_registro(item: dict, files, comentario: str = "",
                       overview=None, textos: dict | None = None) -> dict:
    """As chaves que a linha leva para o HTML montar a descrição do banco.

    `nf_anexada` diz se há nota fiscal anexada (`tem_nf_anexada`): é ela, e
    não a existência de um número, que autoriza o rótulo "NF" na descrição
    (dono, 01/10/2026).

    `oc_da_descricao` não é o `oc` da linha: aquele é o `achar_oc` cru, que a
    remessa já usa, e este é o que a descrição mostra (inclui a OC escrita no
    campo do documento). `descricao_lancamento` vai crua — limpar e enxugar é
    do HTML, que é quem sabe o limite de cada banco."""
    _, doc, oc = partes_da_descricao(item, files, comentario, overview)
    return {"nf": doc, "oc_da_descricao": oc,
            "nf_anexada": tem_nf_anexada(files, textos),
            "descricao_lancamento": (item.get("description") or "").strip(),
            "utilidade": eh_utilidade(item)}


_MEDICAO = re.compile(r"-\s*(\d+)\s*-\s*Medi[çc][ãa]o:\s*(\d+)")


def contrato_e_medicao(descricao) -> tuple[str, str] | None:
    """(contrato, medição) da descrição de mão de obra, ou None.

    Um lugar só para o padrão: a planilha (`monta_descricao`) e o HTML dos
    pagamentos escrevem a mesma forma curta, "C <contrato> M <medição>"."""
    m = _MEDICAO.search(descricao or "")
    return (m.group(1), m.group(2)) if m else None


_PONTO_ENTRE_DIGITOS = re.compile(r"(?<=\d)\.(?=\d)")
_PALAVRA_DO_NUMERO = re.compile(r"[A-Za-z0-9]+")


def palavras_do_numero(texto) -> list[str]:
    """As palavras do nº do documento/OC, a divisão que os dois leitores dividem.

    O ponto entre dígitos some sem virar espaço ("1.234" é "1234"); barra e
    hífen separam ("5678/5679" são duas notas; "12.345/B-2" vira 12345, B, 2).
    A planilha e o HTML dos pagamentos usam esta mesma divisão."""
    s = _PONTO_ENTRE_DIGITOS.sub("", sem_acento(str(texto or "")))
    return _PALAVRA_DO_NUMERO.findall(s)


def numero_tem_4_digitos(palavras) -> bool:
    """Só número com ao menos 4 dígitos seguidos é tirado da descrição: o curto
    ("10") pode ser lote, e tirá-lo perde o casamento por lote do Anexar."""
    return any(re.search(r"\d{4}", p) for p in palavras)


_ROTULOS_DE_NOTA = ("nf", "nfe", "nota")


def tira_rotulo_de_nota(saida: list[str]) -> None:
    """Tira do FIM de `saida` (palavras já escritas) o rótulo de nota que
    precede o número do documento: NF, NFE, NF-E (que chega como "NF", "E") ou
    NOTA. O número é reescrito no fim da descrição, com ou sem "NF" conforme a
    nota esteja anexada: o rótulo do texto livre inventaria um documento ou
    sairia em dobro ("NF NF 1234"; revisão final, 01/10/2026). Mexe na lista
    no lugar."""
    def chave(t):
        return re.sub(r"[^a-z0-9]", "", sem_acento(t).casefold())
    if len(saida) >= 2 and chave(saida[-1]) == "e" and chave(saida[-2]) == "nf":
        del saida[-2:]
    elif saida and chave(saida[-1]) in _ROTULOS_DE_NOTA:
        saida.pop()


def descricao_sem_repeticao(descr: str, cc: str, doc: str,
                            limite: int = 110) -> str:
    """A descrição do lançamento para ir ANTES do documento na planilha.

    Compara por palavras inteiras, sem acento nem caixa: tira o centro de custo
    do começo (CC "LT 1" não come o "LT 10") e a sequência do número do
    documento onde a descrição já o traz (só com 4+ dígitos). Corta em
    fronteira de palavra no `limite`; o documento é escrito à parte e nunca
    é cortado (dono, 01/10/2026)."""
    def chaves(t):
        return [re.sub(r"[^a-z0-9]", "", sem_acento(p).casefold()) for p in t]
    tokens = (descr or "").split()
    ks = chaves(tokens)
    cck = [k for k in chaves((cc or "").split()) if k]
    if cck:
        vivos = [i for i, k in enumerate(ks) if k]
        if [ks[i] for i in vivos[:len(cck)]] == cck:
            corte = vivos[len(cck) - 1] + 1
            tokens, ks = tokens[corte:], ks[corte:]
    palavras = palavras_do_numero(doc)
    alvo = [p.casefold() for p in palavras]
    if alvo and numero_tem_4_digitos(palavras):
        saida, i, n = [], 0, len(alvo)
        while i < len(tokens):
            if ks[i] and ks[i:i + n] == alvo:
                i += n
                tira_rotulo_de_nota(saida)
                continue
            saida.append(tokens[i])
            i += 1
        tokens = saida
    texto = ""
    for t in tokens:
        nova = f"{texto} {t}".strip()
        if len(nova) > limite:
            break
        texto = nova
    return texto.strip(" -:|")


def monta_descricao(item: dict, files, comentario: str = "", overview=None,
                    arrecadacao: bool = False,
                    textos: dict | None = None) -> str:
    cc, doc, oc = partes_da_descricao(item, files, comentario, overview)

    # Água/energia: o que identifica é a descrição (UC, mês, casa). O "número
    # da NF" ali é o número da fatura e não ajuda ninguém a conferir.
    if eh_utilidade(item):
        partes = [p for p in (cc, (item.get("description") or "").strip()) if p]
        if oc:
            partes.append(f"OC {oc}")
        return " ".join(partes).strip()

    partes = [cc] if cc else []
    if doc and not oc:
        # Documento SEM OC leva também a descrição do lançamento, antes do
        # documento (dono, 01/10/2026); medição segue a forma curta abaixo.
        descr = (item.get("description") or "").strip()
        if descr and not contrato_e_medicao(descr):
            descr = descricao_sem_repeticao(descr, cc, doc)
            if descr:
                partes.append(descr)
    if doc:
        # Ficha de arrecadação (tributo, taxa, órgão público) não tem
        # cedente nem Nota Fiscal atrás (`ocr_boleto.eh_arrecadacao`, a
        # mesma régua que rotula "ARRECADAÇÃO" na janela de confirmação): o
        # campo do documento é só uma referência — o nº do DARF da Receita
        # Federal, por exemplo —, e escrever "NF" ali inventa um documento
        # que não existe (dono, 22/09/2026).
        # Tampouco rotula "NF" sem nota fiscal anexada: o número do documento
        # da prefeitura, por exemplo, não é de nota (dono, 01/10/2026).
        partes.append(f"NF {doc}" if (not arrecadacao
                                      and tem_nf_anexada(files, textos)) else doc)
    if oc:
        partes.append(f"OC {oc}")
    if not doc and not oc:
        medicao = contrato_e_medicao(item.get("description"))
        if medicao:
            partes += [f"C {medicao[0]}", f"M {medicao[1]}"]
        elif item.get("description"):
            # 40 caracteres cortavam exatamente onde mora o que distingue as
            # linhas ("... - CASA 1/2/3"), deixando-as idênticas na planilha.
            partes.append(item["description"].strip()[:110])
    return " ".join(partes).strip()


# --------------------------------------------------------------------------
# Cruzamento documento × lançamento
# --------------------------------------------------------------------------
_CHAVE_NFE = re.compile(r"(?<!\d)(\d{44})(?!\d)")
_RUIDO_RAZAO = {
    "ltda", "me", "epp", "eireli", "cia", "com", "comercio", "industria",
    "servicos", "distribuidora", "materiais", "construcao", "empreendimentos",
    "engenharia", "produtos", "grupo", "casa",
}
_RUIDO_ENDERECO = {"casa", "obra", "quadra", "lote", "bloco", "pos", "area",
                   "terreno", "etapa", "fase", "loteamento", "residencial"}


def dados_da_chave_nfe(chave44: str) -> dict:
    """Desmonta a chave de acesso da NF-e (44 dígitos).

    cUF(2) AAMM(4) CNPJ(14) mod(2) série(3) nNF(9) tpEmis(1) cNF(8) cDV(1).
    Vem de graça no nome do anexo: dá para conferir número e emitente sem
    baixar PDF nenhum.
    """
    return {"uf": chave44[0:2], "aamm": chave44[2:6], "cnpj": chave44[6:20],
            "modelo": chave44[20:22], "serie": chave44[22:25],
            "numero": str(int(chave44[25:34]))}


def _cnpj_fmt(c: str) -> str:
    return f"{c[0:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:14]}" if len(c) == 14 else c


def _total_de_parcelas(item: dict) -> int:
    try:
        return int(item.get("numberOfFinancingInstallments") or 0)
    except (TypeError, ValueError):
        return 0


def _valor_nos_textos(valor: float, textos) -> bool:
    """O valor aparece, INTEIRO, em algum dos textos?

    Com fronteira de dígito (dono, 01/10/2026): "500,00" não está em
    "1.500,00" — substring dava "valor ✓" a uma NF de R$ 1.500,00 num
    lançamento de R$ 500,00, e em Pix é a única prova de valor."""
    if not valor:
        return False
    br = f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    junto = " ".join(textos)
    for a in {br, br.replace(".", ""), f"{valor:.2f}".replace(".", ",")}:
        if re.search(r"(?:(?<![\d.,])|(?<=\.\.\.))" + re.escape(a)
                     + r"(?!\d|[.,]\d)", junto):
            return True
    return False


#: Valor em dinheiro escrito no texto: "1.234,56", "726,48" (com fronteira de
#: dígito, como no `_valor_nos_textos`).
_DINHEIRO_NO_TEXTO = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+,\d{2}|\d{1,3},\d{2})(?!\d|[.,]\d)")


def _e_documento_de_boleto(files, provas) -> bool:
    """Anexo que é boleto (rótulo, nome ou linha digitável com DV fechando):
    ali quem prova o valor é o código de barras, que tem trava própria
    ("valor do boleto diverge"), e o resto do texto é histórico e juros."""
    for f in files or ():
        if "boleto" in chave(f"{f.get('tagName') or ''} {f.get('filename') or ''}"):
            return True
    for t in provas:
        for linha in (t or "").splitlines():
            d = ocr_boleto.digitos(linha)
            for tamanho in (47, 48):
                if any(ocr_boleto.valida(d[i:i + tamanho])
                       for i in range(0, max(len(d) - tamanho, -1) + 1)):
                    return True
    return False


# --------------------------------------------------------------------------
# Apólice de seguro: o valor é o PRÊMIO TOTAL
# --------------------------------------------------------------------------
#: Cabeçalho do demonstrativo de prêmio. A apólice tem dezenas de valores
#: (prêmio líquido, IOF, coberturas, franquias), e o do lançamento pode
#: aparecer como prêmio LÍQUIDO: "valor ✓" por achar o número em qualquer
#: lugar deixou passar um reembolso lançado pelo líquido (03/09/2026).
_PREMIO_TOTAL_MESMA_LINHA = re.compile(
    r"pr[eê]mio\s+total\s*:?\s*R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2})(?!\d)", re.I)
#: Só o cabeçalho do DEMONSTRATIVO ("PRÊMIO LÍQUIDO … PRÊMIO TOTAL"): a frase
#: das condições ("o prêmio total poderá ser fracionado") seguida de uma linha
#: de limites e franquias faria a franquia virar o total (revisão de dinheiro).
_PREMIO_TOTAL_CABECALHO = re.compile(
    r"pr[eê]mio\s+l[ií]quido[^\n]*pr[eê]mio\s+total[^\n]*\n([^\n]*)", re.I)
_REAIS = re.compile(r"R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2})(?!\d)")
#: "PARC. VALOR VENC." e as linhas "1 R$ 1.309,51 04/01/2027" logo abaixo.
_PARCELAS_DO_PREMIO = re.compile(
    r"parc\.?\s+valor\s+venc\.?[^\n]*\n((?:[ \t]*\d{1,2}[ \t]+R\$\s*[\d.]+,\d{2}[ \t]+\d{2}/\d{2}/\d{4}[^\n]*\n?)+)",
    re.I)


def _reais(s: str) -> float:
    return round(float(s.replace(".", "").replace(",", ".")), 2)


def premio_da_apolice(texto: str) -> tuple[float, list[float]] | None:
    """(prêmio total, valores das parcelas do prêmio) de uma apólice; None se
    o texto não é apólice ou se as duas leituras não fecham entre si.

    Medido em 29 apólices RCPM reais (09 a 11/2026): o total é a última
    quantia em R$ da linha abaixo do cabeçalho "PRÊMIO LÍQUIDO ... PRÊMIO
    TOTAL MOEDA", e a tabela "PARC. VALOR VENC." soma o mesmo valor. Quando
    há tabela de parcelas e ela NÃO soma o total, a leitura é suspeita
    (outro leiaute) e nada se afirma."""
    if not texto or not re.search(r"ap[oó]lice", texto, re.I):
        return None
    total = None
    m = _PREMIO_TOTAL_MESMA_LINHA.search(texto)
    if m:
        total = _reais(m.group(1))
    else:
        m = _PREMIO_TOTAL_CABECALHO.search(texto)
        valores = _REAIS.findall(m.group(1)) if m else []
        if valores:
            total = _reais(valores[-1])
    if not total:
        return None
    parcelas = []
    p = _PARCELAS_DO_PREMIO.search(texto)
    if p:
        parcelas = [_reais(v) for v in _REAIS.findall(p.group(1))]
        if parcelas and abs(sum(parcelas) - total) > 0.01:
            return None
    return total, parcelas


def _boleto_com_o_valor(provas, valor: float) -> bool:
    """Alguma linha digitável com DV fechando traz embutido este valor?"""
    alvo = round(valor, 2)
    for t in provas:
        for linha in (t or "").splitlines():
            d = ocr_boleto.digitos(linha)
            for tamanho in (47, 48):
                for i in range(0, max(len(d) - tamanho, -1) + 1):
                    trecho = d[i:i + tamanho]
                    if ocr_boleto.valida(trecho):
                        v = ocr_boleto.valor_embutido(trecho)
                        if v is not None and round(float(v), 2) == alvo:
                            return True
    return False


def _conferir_premio(item: dict, provas) -> tuple[str, bool] | None:
    """Anexo que é apólice com prêmio total legível: o valor do lançamento
    tem de ser o prêmio total (ou, em título parcelado, uma parcela do
    prêmio; em título pago em parte, o total pago + o que falta). Qualquer
    outro é VALOR DIVERGE — mesmo que o número apareça em outro ponto da
    apólice. None = nenhuma apólice legível; segue a regra geral."""
    lidas = [x for x in (premio_da_apolice(t) for t in provas) if x]
    if not lidas:
        return None
    valor = round(valor_do_item(item), 2)
    aceitos = {valor, round(valor + ja_pago_do_item(item), 2)}
    for total, parcelas in lidas:
        if total in aceitos:
            return "valor ✓ (prêmio total da apólice)", False
        if len(parcelas) > 1 and valor in parcelas:
            return "valor ✓ (parcela do prêmio da apólice)", False
    # Acusar só com certeza do que se compara: título de UMA parcela
    # confirmada, ou apólice que lista as parcelas do prêmio. O seguro de
    # obra em 4 vezes traz só "Prêmio Total" e o lançamento é a parcela
    # (medido 25/11/2026): ali quem prova é o boleto, e a regra de sempre vale.
    try:
        uma_parcela = int(item.get("numberOfFinancingInstallments") or 0) == 1
    except (TypeError, ValueError):
        uma_parcela = False
    if not uma_parcela and not any(len(parcelas) > 1 for _, parcelas in lidas):
        return None
    # O valor provado FORA da apólice (o boleto avulso de uma parcela, que
    # pode vir com juros) não se contradiz pela apólice: a régua de sempre
    # decide. A própria apólice costuma trazer a ficha do prêmio inteiro, e
    # essa não salva o lançamento (revisão de dinheiro, 25/11/2026).
    if _boleto_com_o_valor(provas, valor) or _valor_nos_textos(
            valor, [t for t in provas if not premio_da_apolice(t)]):
        return None
    total = lidas[0][0]
    return (f"VALOR DIVERGE: prêmio total da apólice {brl(total)} × lançamento "
            f"{brl(valor_do_item(item))}"), True


def _valor_unico_diferente(item: dict, provas, files=()) -> float | None:
    """O ÚNICO valor em dinheiro dos anexos, quando ele não é o do lançamento.

    Caso de 05/11/2026 (dono, 06/11): o recibo da semana nova num lançamento
    lido com o valor da semana anterior saiu "valor ?" e APTO. Só conta o anexo com UM valor: NF de itens e
    demonstrativo têm vários números e nenhum deles é "o" valor — medido em
    398 títulos reais de 09/10 a 06/11/2026 com texto no anexo, nenhum
    barrado; ler o "valor total" rotulado barraria dois DARFs pagos certos.
    Título pago em parte aceita também o total (o que falta + o já pago).
    Só título de UMA parcela confirmada (`numberOfFinancingInstallments` 1):
    a NF de R$ 1.500 de uma compra em três vezes de R$ 500 é o normal. E
    nunca boleto (`_e_documento_de_boleto`). None = nada a acusar."""
    try:
        if int(item.get("numberOfFinancingInstallments") or 0) != 1:
            return None
    except (TypeError, ValueError):
        return None
    if _e_documento_de_boleto(files, provas):
        return None
    achados = {round(float(v.replace(".", "").replace(",", ".")), 2)
               for t in provas for v in _DINHEIRO_NO_TEXTO.findall(t or "")}
    achados.discard(0.0)
    if len(achados) != 1:
        return None
    valor = valor_do_item(item)
    aceitos = {round(valor, 2), round(valor + ja_pago_do_item(item), 2)}
    unico = next(iter(achados))
    return None if unico in aceitos or not valor else unico


# --------------------------------------------------------------------------
# CNPJ escrito no TEXTO da nota
# --------------------------------------------------------------------------
_CNPJ_NO_TEXTO = re.compile(r"(?<!\d)\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}(?!\d)")
#: Rótulos do bloco do COMPRADOR (o CNPJ dele não é o do emitente) e do bloco
#: de quem VENDE. Um CNPJ pertence ao último rótulo que o precede.
_PAPEL_DO_PAGADOR = re.compile(
    r"tomador|destinat[aá]rio|pagador|sacado|cliente|adquirente", re.I)
_PAPEL_DO_EMITENTE = re.compile(
    r"emitente|prestador|benefici[aá]rio|cedente|fornecedor", re.I)
#: "cliente" também aparece em "SAC cliente" e "Central do cliente" no cabeçalho
#: da nota: ali não abre o bloco do comprador.
_CLIENTE_DE_ATENDIMENTO = re.compile(
    r"(?:\bsac|atendimento\s+ao|central\s+do)\s*$", re.I)
#: O rótulo "cliente" só vale para os CNPJs logo depois dele.
_ALCANCE_DO_CLIENTE = 300
_E_DANFE = re.compile(r"danfe|documento\s+auxiliar", re.I)
_E_BOLETO_TEXTO = re.compile(
    r"ficha\s+de\s+compensa|recibo\s+do\s+pagador|benefici[aá]rio|linha\s+digit", re.I)
_PERTO_DE_BANCO = re.compile(r"banco|institui[cç][aã]o\s+financeira", re.I)


def cnpjs_do_emitente(texto: str) -> list[str]:
    """Os CNPJs com DV válido que podem ser do EMITENTE, por BLOCO.

    Depois de um rótulo de tomador/destinatário/pagador/sacado, os CNPJs até o
    próximo rótulo de emitente/prestador/beneficiário/cedente são do bloco do
    comprador: na DANFE o rótulo DESTINATÁRIO fica longe do CNPJ, e uma janela
    de caracteres não o alcança. Sem rótulo antes, vale como emitente. Na
    DANFE o PRIMEIRO CNPJ do documento é o do emitente, qualquer que seja o
    rótulo. Em boleto/ficha de compensação o CNPJ do BANCO também fica de fora
    (o do beneficiário vale). Dono, 01/10/2026."""
    texto = texto or ""
    marcas = []
    for m in _PAPEL_DO_PAGADOR.finditer(texto):
        alcance = None
        if m.group(0).casefold() == "cliente":
            if _CLIENTE_DE_ATENDIMENTO.search(texto[max(0, m.start() - 20):m.start()]):
                continue
            alcance = m.end() + _ALCANCE_DO_CLIENTE
        marcas.append((m.start(), True, alcance))
    marcas += [(m.start(), False, None)
               for m in _PAPEL_DO_EMITENTE.finditer(texto)]
    marcas.sort(key=lambda t: t[0])
    danfe = bool(_E_DANFE.search(texto))
    boleto = bool(_E_BOLETO_TEXTO.search(texto))
    achados, primeiro = [], True
    for m in _CNPJ_NO_TEXTO.finditer(texto):
        cnpj = regras.documento_valido(m.group(0))
        if len(cnpj) != 14:
            continue
        era_primeiro, primeiro = primeiro, False
        no_bloco_do_comprador = False
        for pos, comprador, alcance in marcas:
            if pos < m.start():
                no_bloco_do_comprador = comprador and (
                    alcance is None or m.start() <= alcance)
            else:
                break
        if no_bloco_do_comprador and not (danfe and era_primeiro):
            continue
        if boleto:
            # Só a janela logo antes do CNPJ, na mesma linha: "banco" lá no
            # começo da linha não é do CNPJ do fim; e "banco ... beneficiário
            # <cnpj>" é o beneficiário.
            ini = max(texto.rfind(chr(10), 0, m.start()) + 1, m.start() - 40)
            janela = texto[ini:m.start()]
            bancos = list(_PERTO_DE_BANCO.finditer(janela))
            if bancos and "benefici" not in janela[bancos[-1].end():].casefold():
                continue
        if cnpj not in achados:
            achados.append(cnpj)
    return achados


def conferir_cnpj_da_nota(favorecido: str, pago_para: str, participantes,
                          files, textos: dict) -> tuple[str, str]:
    """Cruza o CNPJ do EMITENTE escrito nos anexos de NF com o do cadastro.

    Devolve `(resultado, texto)`: "" (nada a dizer — sem CNPJ no texto ou sem
    documento no cadastro), "ok", "filial" (raiz igual) ou "diverge". O
    documento do cadastro é o CNPJ do favorecido nos Contatos e/ou o da chave
    Pix do lançamento; CPF não entra (nota de pessoa jurídica não o traz)."""
    conhecidos = []
    do_contato = regras.documento_valido(
        (participantes or {}).get(util.norm_espaco(favorecido)) or "")
    achado = _CNPJ_NO_TEXTO.search(pago_para or "")
    do_pix = regras.documento_valido(achado.group(0)) if achado else ""
    for d in (do_contato, do_pix):
        if len(d) == 14 and d not in conhecidos:
            conhecidos.append(d)
    if not conhecidos:
        return "", ""
    da_nota = []
    for f in files or ():
        texto = (textos or {}).get(f.get("downloadUrl") or "") or ""
        if texto and tem_nf_anexada([f], textos):
            da_nota += [c for c in cnpjs_do_emitente(texto) if c not in da_nota]
    if not da_nota:
        return "", ""
    if any(c in conhecidos for c in da_nota):
        return "ok", "CNPJ ✓"
    if any(c[:8] == k[:8] for c in da_nota for k in conhecidos):
        return "filial", "CNPJ ✓ (filial: mesma raiz do cadastro)"
    return "diverge", (f"CNPJ DIVERGE: nota {', '.join(_cnpj_fmt(c) for c in da_nota)}"
                       f" × cadastro {', '.join(_cnpj_fmt(c) for c in conhecidos)}")


#: Os rótulos de QUEM RECEBE no boleto. "Sacador/Avalista": no boleto emitido
#: por intermediário (securitizadora, plataforma de cobrança), quem VENDEU
#: aparece ali e o beneficiário é o intermediário — os dois contam.
_ROTULO_DE_QUEM_RECEBE = re.compile(
    r"benefici[aá]rio(?:\s+final)?|cedente|sacador\s*/?\s*avalista|sacador|avalista", re.I)
#: Onde o bloco de quem recebe acaba: o rótulo seguinte de outro papel, ou
#: o campo de texto livre (instruções citam NF e CNPJ de terceiros).
_FIM_DO_BLOCO = re.compile(
    r"pagador|\bsacado\b|instru[cç]|benefici[aá]rio|cedente|sacador|avalista|"
    r"local\s+de\s+pagamento|nosso\s+n|uso\s+do\s+banco|data\s+do\s+documento", re.I)
#: O CNPJ do bloco vem logo depois do rótulo (mesma linha ou a de baixo).
_ALCANCE_DO_BLOCO = 160


def cnpjs_do_beneficiario(texto: str) -> list[str]:
    """CNPJs que o BOLETO atribui a quem recebe: o PRIMEIRO CNPJ válido do
    bloco de cada rótulo Beneficiário/Cedente/Sacador/Avalista, até o rótulo
    seguinte ou o fim do alcance. CNPJ solto em instrução, cabeçalho ou nota
    junta no mesmo PDF não conta (revisão de dinheiro, 09/11/2026: qualquer
    CNPJ do fornecedor no texto dava "beneficiário ✓" a boleto alheio)."""
    texto = texto or ""
    achados = []
    for m in _ROTULO_DE_QUEM_RECEBE.finditer(texto):
        trecho = texto[m.end():m.end() + _ALCANCE_DO_BLOCO]
        fim = _FIM_DO_BLOCO.search(trecho)
        if fim:
            trecho = trecho[:fim.start()]
        for c in _CNPJ_NO_TEXTO.finditer(trecho):
            cnpj = regras.documento_valido(c.group(0))
            if len(cnpj) == 14:
                if cnpj not in achados:
                    achados.append(cnpj)
                break
    return achados


def conferir_beneficiario_do_boleto(texto_boleto: str, favorecido: str, pago_para: str,
                                    participantes, files, textos: dict,
                                    aceitos=()) -> tuple[str, str]:
    """Autentica o BOLETO: o CNPJ de quem recebe (beneficiário ou
    sacador/avalista) tem de ser o do EMITENTE DA NOTA anexada ou o do
    CADASTRO do favorecido (dono, 09/11/2026: "autenticar o boleto, pra ver se
    é da mesma empresa que emitiu a NF e a mesma que está no cadastro").

    Devolve `(resultado, texto)`: "" quando não há o que comparar (boleto sem
    CNPJ legível, ou nem nota nem cadastro com CNPJ), "ok", "filial" (mesma
    raiz) ou "diverge". O boleto que vem no MESMO PDF da nota traz os dois
    CNPJs no texto; a
    conferência lê só o bloco de quem recebe (`cnpjs_do_beneficiario`) e,
    como emitente da nota, só a parte de antes do boleto."""
    do_boleto = cnpjs_do_beneficiario(texto_boleto)
    if not do_boleto:
        return "", ""
    da_nota = []
    for f in files or ():
        if not tem_nf_anexada([f], textos):
            continue
        for m in _CHAVE_NFE.finditer(f.get("filename") or ""):
            c = regras.documento_valido(dados_da_chave_nfe(m.group(1))["cnpj"])
            if len(c) == 14 and c not in da_nota:
                da_nota.append(c)
        texto = (textos or {}).get(f.get("downloadUrl") or "") or ""
        if texto == texto_boleto:
            # NF e boleto no mesmo PDF: o emitente é o da parte da NOTA, antes
            # de o boleto começar; o beneficiário do boleto não pode
            # confirmar a si mesmo.
            inicio = _E_BOLETO_TEXTO.search(texto)
            texto = texto[:inicio.start()] if inicio else ""
        if texto:
            da_nota += [c for c in cnpjs_do_emitente(texto) if c not in da_nota]
    do_cadastro = []
    contato = regras.documento_valido(
        (participantes or {}).get(util.norm_espaco(favorecido)) or "")
    achado = _CNPJ_NO_TEXTO.search(pago_para or "")
    pix = regras.documento_valido(achado.group(0)) if achado else ""
    for d in (contato, pix):
        if len(d) == 14 and d not in do_cadastro:
            do_cadastro.append(d)
    if not (da_nota or do_cadastro):
        return "", ""
    # `aceitos`: CNPJ (ou raiz) que o dono cadastrou para este fornecedor no
    # regras_fornecedor.json — a empresa do grupo que emite a cobrança, a
    # securitizadora (`regras.beneficiarios_aceitos`).
    if any(c == a or c[:8] == a for c in do_boleto for a in aceitos or ()):
        return "ok", "beneficiário ✓ (aceito no cadastro de regras)"
    iguais = [n for n, refs in (("NF", da_nota), ("cadastro", do_cadastro))
              if any(c in refs for c in do_boleto)]
    if iguais:
        return "ok", f"beneficiário ✓ (= {' e '.join(iguais)})"
    if any(c[:8] == r[:8] for c in do_boleto for r in da_nota + do_cadastro):
        return "filial", "beneficiário ✓ (filial: mesma raiz)"
    lados = ([f"NF {', '.join(_cnpj_fmt(c) for c in da_nota)}"] if da_nota else []) + \
            ([f"cadastro {', '.join(_cnpj_fmt(c) for c in do_cadastro)}"] if do_cadastro else [])
    return "diverge", (f"BENEFICIÁRIO DIVERGE: boleto "
                       f"{', '.join(_cnpj_fmt(c) for c in do_boleto)} × {' × '.join(lados)}")


#: Como os documentos escrevem quadra e lote, levados à sigla do ERP antes de
#: procurar (dono, 28/10/2026: "dificuldade para achar o LT … para não
#: pagarmos nada errado"). Espaços contados (`[ \t]{0,3}`), nunca `\s*`: não
#: atravessa linha e não fica quadrático em texto de OCR cheio de brancos.
#: "Q." e "L." só valem num par ("Q. 9 L. 7"): soltos são quantidade.
_E = r"[ \t]{0,3}"
_SINONIMOS_ENDERECO = (
    (re.compile(r"\bQ\." + _E + r"(\d{1,4}[A-Z]?)" + _E + r"[,;\-]?" + _E + r"L\." + _E + r"(?=\d)"),
     r"QD \1 LT "),
    (re.compile(r"\b(?:QUADRAS?|QDA|QDS)(?=" + _E + r"[.:\-]?" + _E + r"\d)"), "QD "),
    (re.compile(r"\b(?:LOTES?|LTS|LT\.)(?=" + _E + r"[.:\-]?" + _E + r"\d)"), "LT "),
    (re.compile(r"(\bQD" + _E + r"[.:\-]?" + _E + r"\d{1,4}[A-Z]?" + _E + r"[,;\-]?" + _E
                + r")L\.(?=" + _E + r"\d)"), r"\1LT "),
    # Colado pelo OCR ou pelo ERP: "QD129LT71" → "QD 129 LT 71".
    (re.compile(r"(?<=\d)(?=(?:QD|LT)[ \t]?\d)"), " "),
    (re.compile(r"\b(QD|LT)(?=\d)"), r"\1 "),
)

#: Depois do número, o que mostra que NÃO é lote: decimal ou data ("LT 18,0000",
#: "7 - 12/10"), e unidade de quantidade ("5 UN", "20 SACOS").
_NAO_E_LOTE = (r"(?![.,]\d)(?!/\d{1,2}/\d)(?!/\d{4})(?!" + _E + r"(?:UN|UND|UNID|SC|SACOS?|KG|M2|M3|M|PC|PCS|CX|L|"
               r"LITROS?|GL|ML)\b)")

#: QD/LT/CASA/CS + número, com ou sem pontuação entre os dois ("LT 11",
#: "LT.11", "LT-11", "LT: 11"); o número pode ter UMA letra colada ou com
#: hífen ("LT 71A", "LT 71-A", "QD 26A"), e o lote pode vir em lista ("LT 10,
#: 11 e 12", "LT 10/11", "LT 10-11" sem espaço, "LOTES 71A, 71B"). A lista é só
#: de LT: "QD 5 E LT 7" não pode virar uma lista de quadras.
#: A letra do número também vem SEPARADA por um espaço ("QD 26 A LT 11": a NF
#: de 09/11/2026 saiu "QD 26A não aparece"), mas só quando ela fecha o número
#: — depois dela vem o fim da linha, pontuação ou a próxima sigla. Sem essa
#: condição "LT 11 A 15" (faixa) e "LT 11 A PARTIR" virariam o lote 11A. E o
#: "E" nunca é letra solta: é o "e" de "QD 5 E LT 7" e da lista de lotes.
_LETRA_SOLTA = r"[ \t](?=[A-DF-Z](?![ \t]{0,3}/)[ \t]{0,3}(?:[\r\n,;)\-]|$|(?:QD|LT|CASA|CS)\b))"
_LETRA = r"(?:-?|" + _LETRA_SOLTA + r")"
_TOKEN_ENDERECO = re.compile(
    r"\b(QD|LT|CASA|CS)" + _E + r"[.:\-]?" + _E + r"(\d{1,4})(?:" + _LETRA + r"([A-Z]))?\b"
    + _NAO_E_LOTE
    + r"((?:(?:" + _E + r"(?:,|/|\bE\b)" + _E + r"|-)\d{1,3}(?:" + _LETRA + r"[A-Z])?\b"
    + _NAO_E_LOTE + r")*)")
_ITEM_DA_LISTA = re.compile(r"(\d{1,3})(?:" + _LETRA + r"([A-Z]))?")

#: Distância máxima (caracteres) entre o fim da quadra e o lote do mesmo par.
PERTO_DA_QUADRA = 15


def _normalizar_endereco(texto: str) -> str:
    alvo = sem_acento(texto or "").upper()
    for regra, troca in _SINONIMOS_ENDERECO:
        alvo = regra.sub(troca, alvo)
    return alvo


def _numero(n: str, letra: str = "") -> str:
    """"007" e "7" são o mesmo lote; a letra fica ("71A")."""
    return (n.lstrip("0") or "0") + (letra or "")


def _sequencia_de_endereco(alvo: str) -> list[tuple[str, str, int, int]]:
    """[(sigla, número, início, fim)] de um texto JÁ normalizado, na ordem,
    com as listas de lote abertas (os itens herdam a posição do token)."""
    saida = []
    for m in _TOKEN_ENDERECO.finditer(alvo):
        sigla, numero, letra, resto = m.groups()
        saida.append((sigla, _numero(numero, letra), m.start(), m.end()))
        if sigla == "LT" and resto:
            saida.extend(("LT", _numero(n, l), m.start(), m.end())
                         for n, l in _ITEM_DA_LISTA.findall(resto))
    return saida


def _tokens_de_endereco(texto: str) -> list[str]:
    """Os tokens QD/LT/CASA/CS de um texto, canonizados em "LETRA NÚMERO".

    Comparar por TOKEN (e não por substring do texto cru) é o que permite ao
    ERP escrever "LT 11" e à NF do fornecedor escrever "LT.11" e as duas
    baterem: antes, a busca de "LT 11" (com espaço) dentro do texto do anexo
    falhava contra "LT.11" (com ponto), e a linha dizia "LT 11 não aparece"
    quando ele estava ali, só com outra pontuação (dono, 22/09/2026).
    """
    return list(dict.fromkeys(f"{sigla} {numero}" for sigla, numero, _i, _f in
                              _sequencia_de_endereco(_normalizar_endereco(texto))))


def _pares_quadra_lote(texto: str) -> set[tuple[str, str]]:
    """{(quadra, lote)}: o LT casa com a quadra logo antes dele, na MESMA
    linha e a até `PERTO_DA_QUADRA` caracteres — senão a quadra do cabeçalho
    de um pedido casaria com o "LT 5" (litro) de um item lá embaixo."""
    pares = set()
    for linha in _normalizar_endereco(texto).splitlines():
        quadra, fim_da_quadra = None, -1
        for sigla, numero, inicio, fim in _sequencia_de_endereco(linha):
            if sigla == "QD":
                quadra, fim_da_quadra = numero, fim
            elif sigla == "LT" and quadra is not None:
                if inicio - fim_da_quadra <= PERTO_DA_QUADRA:
                    pares.add((quadra, numero))
    return pares


def _so_digitos(lote: str) -> str:
    return re.sub(r"\D", "", lote)


def _lote_parecido(a: str, b: str) -> bool:
    """Mesmo lote lido torto pelo OCR: a letra comida ("7" × "7A") ou lida
    como dígito ("74" × "7A", "78" × "7B"). "7A" × "7B" NÃO é parecido."""
    if a == b:
        return True
    if a.isdigit() != b.isdigit():
        so_num, com_letra = (a, b) if a.isdigit() else (b, a)
        base = _so_digitos(com_letra)
        return so_num == base or (len(so_num) == len(base) + 1 and so_num.startswith(base))
    return False


def _enderecos(item: dict) -> tuple[list[str], list[str]]:
    """Duas formas de identificar o imóvel, porque as duas pontas escrevem
    diferente: estruturado (`QD 18`, `LT 8`) como o ERP escreve, e o nome do
    logradouro como a conta da concessionária escreve."""
    cc = centro_de_custo(item)
    fonte = f"{cc} {item.get('description') or ''}"
    estruturados = _tokens_de_endereco(fonte)
    ruas = [p for p in re.findall(r"[A-Za-z]{4,}", sem_acento(cc))
            if p.lower() not in _RUIDO_ENDERECO]
    return estruturados, ruas


def _conferir_endereco(item: dict, textos) -> tuple[str, bool]:
    """(texto, divergiu) para QUALQUER linha com QD/LT.

    Há fornecedor que anexa o pedido, e no pedido está o endereço da obra —
    daí a pergunta "o boleto é mesmo desta casa?". Ela vale para todo
    fornecedor que anexe pedido ou orçamento, então a checagem é geral.

    Desfechos (dono, 28/10/2026, "para não pagarmos nada errado"):
    - ✓ quando a quadra do lançamento E um lote dele estão no anexo — e,
      havendo no anexo um par quadra+lote nessa quadra, o par tem de ser o
      do lançamento (pedido de várias obras não confere por token solto);
    - "⚠ LOTE DIFERENTE" quando o anexo afirma outro par quadra+lote na
      quadra do lançamento e nenhum lote dele aparece — antes isso saía "✓"
      só pela quadra. É AVISO, não divergência: o endereço da sede ou da loja
      no boleto (Goiânia escreve tudo em Qd./Lt.) daria o mesmo par, e a
      divergência bloqueia o pagamento sem jeito de liberar na tela;
    - "?" para falta de prova: lote não achado, quadra não achada, lote
      parecido (a letra comida ou lida como dígito pelo OCR).
    O segundo elemento fica False: quem decide bloquear é o dono.
    """
    cc = centro_de_custo(item)
    fonte = f"{cc} {item.get('description') or ''}"
    esperados = _tokens_de_endereco(fonte)
    if not esperados:
        return "", False
    do_anexo = "\n".join(textos)
    achados = _tokens_de_endereco(do_anexo)
    qds = [t[3:] for t in esperados if t.startswith("QD ")]
    lts = [t[3:] for t in esperados if t.startswith("LT ")]
    outros = [t for t in esperados if not t.startswith(("QD ", "LT "))]
    qds_ok = [q for q in qds if f"QD {q}" in achados]
    outros_falta = [t for t in outros if t not in achados]

    pares_cc = set()
    for pedaco in [*cc.split("|"), item.get("description") or ""]:
        pares_cc |= _pares_quadra_lote(pedaco)
    quadras_cc = {q for q, _lt in pares_cc} or set(qds)
    pares_anexo = {(q, lt) for q, lt in _pares_quadra_lote(do_anexo) if q in quadras_cc}
    if pares_anexo:
        lts_ok = [lt for lt in lts if any((q, lt) in pares_anexo for q in quadras_cc)]
    else:
        lts_ok = [lt for lt in lts if f"LT {lt}" in achados]

    if lts and qds and not lts_ok and pares_anexo:
        alheios = sorted({lt for _q, lt in pares_anexo})
        if any(_lote_parecido(a, x) for a in alheios for x in lts):
            return (f"endereço ? (anexo LT {', '.join(alheios)} × lançamento "
                    f"LT {', '.join(lts)} — confira a letra do lote)"), False
        return (f"endereço ⚠ LOTE DIFERENTE (anexo QD {', '.join(sorted(quadras_cc))} "
                f"LT {', '.join(alheios)} × lançamento LT {', '.join(lts)} — confira o "
                f"anexo)"), False

    if qds_ok == qds and (lts_ok or not lts) and not outros_falta:
        ok = ([f"QD {', '.join(qds)}"] if qds else []) + \
             ([f"LT {', '.join(lts_ok)}"] if lts_ok else []) + outros
        falta = [lt for lt in lts if lt not in lts_ok]
        if falta:
            ok.append(f"; falta LT {', '.join(falta)}")
        return f"endereço ✓ ({' '.join(ok)})".replace(" ;", ";"), False
    faltando = ([f"QD {q}" for q in qds if q not in qds_ok]
                + ([f"LT {', '.join(lts)}"] if lts and not lts_ok else [])
                + outros_falta)
    if qds and qds_ok == qds:
        return f"endereço ? (QD {', '.join(qds)} ok, {', '.join(faltando)} não aparece)", False
    return f"endereço ? ({', '.join(faltando)} não aparece)", False


def _conferir_utilidade(item, files, textos, provas=None) -> tuple[list[str], bool]:
    """Conta de água/luz: o que identifica é a UC e o endereço, não a 'NF'.
    A UC aparece no NOME do anexo (`000451784501210` para `UC 451784501210`)
    ou no texto dele (Sanesc: "Cadastro 000012345"). `provas`: só os anexos."""
    provas = textos if provas is None else provas
    partes, divergiu = [], False
    uc = unidade_consumidora(item)
    if not uc:
        partes.append("UC ? (não informada na descrição)")
    else:
        # Só o nome e o texto dos ANEXOS: a observação do lançamento é o que
        # o lançamento diz de si mesmo e não prova a UC.
        onde = " ".join([f.get("filename") or "" for f in files] + list(provas))
        if len(uc) >= _UC_LONGA:
            achou = uc in re.sub(r"\D", "", onde) or uc in onde
        else:
            achou = re.search(rf"{_ROTULO_UC}(?<!\d)0*{uc}(?!\d)", onde, re.I)
        if achou:
            partes.append(f"UC {uc} ✓")
        else:
            partes.append(f"UC DIVERGE: {uc} não aparece no anexo")
            divergiu = True

    estruturados, ruas = _enderecos(item)
    if not (estruturados or ruas):
        partes.append("endereço ? (lançamento não diz)")
    elif not textos:
        partes.append("endereço ? (anexo sem texto)")
    else:
        alvo = re.sub(r"\s+", " ", sem_acento(" ".join(textos)).upper())
        tokens_do_anexo = _tokens_de_endereco(" ".join(textos))
        achados = [p for p in estruturados if p in tokens_do_anexo]
        achados += [r for r in ruas if r.upper() in alvo]
        if achados:
            partes.append(f"endereço ✓ ({', '.join(dict.fromkeys(achados))[:40]})")
        else:
            partes.append(f"endereço ? ({', '.join((estruturados + ruas)[:3])} não aparece)")
    return partes, divergiu


def fornecedor_nos_textos(item: dict, textos) -> bool | None:
    """Alguma palavra própria do favorecido (4+ letras, fora do ruído de
    razão social) aparece nos textos? None quando o favorecido não tem
    palavra própria. É a régua do "fornecedor ✓" do `conferir_documento`;
    o `montar_registros` a roda também só nos ANEXOS (`fornecedor_no_anexo`),
    porque a observação do lançamento não prova quem recebe (revisão de
    dinheiro, 20/11/2026)."""
    alvo = chave(" ".join(t for t in textos if t))
    esperados = [p for p in re.findall(r"[a-z0-9]+", chave(item.get("paidTo") or ""))
                 if len(p) >= 4 and p not in _RUIDO_RAZAO]
    if not esperados:
        return None
    return any(t in alvo for t in esperados)


def conferir_documento(item: dict, files, textos, overview=None,
                       textos_valor=None, cruzar_cnpj: bool = True,
                       textos_sem_ocr=None) -> tuple[str, bool]:
    """Cruza o anexo com o lançamento. Devolve (resumo, tem_divergência).

    `textos_valor`: onde o valor pode ser provado — só os ANEXOS. A observação
    do lançamento (`textos` a inclui) é o que o próprio lançamento diz, e não
    prova nada contra ele (dono, 01/10/2026). Sem ele, vale `textos`.

    `textos_sem_ocr`: os anexos com camada de texto, os únicos que podem dizer
    "VALOR DIVERGE" pelo valor único (`_valor_unico_diferente`). Nota escrita à
    mão lida por OCR traz um pedaço só — uma linha do meio, um rabisco virando
    "4,42" — e o alarme saía falso (dono, 26/11/2026: "tem que olhar o valor
    total"). Sem ele (chamada antiga), vale `provas`."""
    partes, divergiu = [], False
    textos = [t for t in textos if t]
    provas = textos if textos_valor is None else [t for t in textos_valor if t]

    if eh_utilidade(item):
        partes, divergiu = _conferir_utilidade(item, files, textos, provas)
        if textos:
            partes.append("valor ✓" if _valor_nos_textos(valor_do_item(item), provas)
                          else "valor ?")
        return " · ".join(partes), divergiu

    # NF: número e emitente, direto da chave de acesso do nome do anexo.
    chaves = [m.group(1) for f in files
              for m in _CHAVE_NFE.finditer(f.get("filename") or "")]
    doc = (item.get("documentNumber") or "").strip()

    # "OC5928" no campo do documento não é número de nota: é a ordem de
    # compra, e tem de ser a MESMA do lançamento. Dois números diferentes ali
    # significam que um dos dois está errado, e alguém precisa olhar.
    oc_real = achar_oc(item, files, "", overview)
    if doc and regras.documento_e_a_oc(doc, oc_real):
        oc_escrita = regras.oc_no_documento(doc) or re.sub(r"\D", "", doc)
        if oc_real and oc_escrita.lstrip("0") != str(oc_real).lstrip("0"):
            partes.append(f"OC DIVERGE: documento {doc} × ordem {oc_real}")
            divergiu = True
        else:
            partes.append(f"OC {oc_escrita} ✓")
        doc = ""                         # não procurar nota fiscal que não existe

    if chaves:
        nfe = dados_da_chave_nfe(chaves[0])
        if doc.isdigit():
            if nfe["numero"] == str(int(doc)):
                partes.append(f"NF {nfe['numero']} ✓")
            else:
                partes.append(f"NF DIVERGE: anexo {nfe['numero']} × lançamento {doc}")
                divergiu = True
        else:
            partes.append(f"NF {nfe['numero']} (lançamento sem nº)")

        achado = re.search(r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}",
                           item.get("paidToBankAccount") or "")
        cnpj_pix = re.sub(r"\D", "", achado.group(0)) if achado else ""
        if cnpj_pix and cruzar_cnpj:
            if cnpj_pix == nfe["cnpj"]:
                partes.append("CNPJ ✓")
            else:
                partes.append(f"CNPJ DIVERGE: NF {_cnpj_fmt(nfe['cnpj'])} × "
                              f"pix {_cnpj_fmt(cnpj_pix)}")
                divergiu = True
    elif doc:
        partes.append("NF ? (sem chave no anexo)")

    if not textos:
        partes.append("valor/fornecedor ? (anexo sem texto)")
        return " · ".join(partes), divergiu

    premio = _conferir_premio(item, provas)
    if premio is not None:
        partes.append(premio[0])
        divergiu = divergiu or premio[1]
    elif _valor_nos_textos(valor_do_item(item), provas):
        partes.append("valor ✓")
    else:
        sem_ocr = provas if textos_sem_ocr is None else [t for t in textos_sem_ocr if t]
        outro = _valor_unico_diferente(item, sem_ocr, files) if sem_ocr else None
        pelo_ocr = (_valor_unico_diferente(item, provas, files)
                    if outro is None and textos_sem_ocr is not None else None)
        if pelo_ocr is not None:
            # Revisão de dinheiro (26/11/2026): o alarme do OCR não some, fica
            # brando. A linha sai `STATUS_OCR_DIFERENTE` (não APTO: desmarcada
            # na remessa, "Olhe" no HTML), e não "documento não bate".
            partes.append(f"{PECA_OCR_DIFERENTE} {brl(pelo_ocr)} — confira o total no anexo)")
        elif outro is None:
            partes.append("valor ?")
        else:
            partes.append(f"VALOR DIVERGE: anexo {brl(outro)} × lançamento "
                          f"{brl(valor_do_item(item))}")
            divergiu = True

    achou = fornecedor_nos_textos(item, textos)
    if achou is None:
        partes.append("fornecedor ?")
    elif achou:
        partes.append("fornecedor ✓")
    else:
        partes.append(f"fornecedor ? ({(item.get('paidTo') or '')[:20]} não aparece)")

    # Só os ANEXOS provam o endereço: a observação é o que o próprio
    # lançamento diz (revisão de 28/10/2026), como no valor.
    endereco, endereco_diverge = _conferir_endereco(item, provas)
    if endereco:
        partes.append(endereco)
    return " · ".join(partes), divergiu or endereco_diverge


# --------------------------------------------------------------------------
# Montagem das linhas
# --------------------------------------------------------------------------
class Resultado(NamedTuple):
    """O que sai da regra de negócio: o que entra e o que ficou de fora.

    Os omitidos viajam junto de propósito. Enquanto "não entrou" era só um
    `continue`, a única forma de descobrir que uma regra tinha errado era
    sentir falta de um pagamento — o que só acontece depois do vencimento.
    """
    contas: dict          # {conta: [linha, ...]}
    omitidos: list        # [{conta, tipo, valor, descricao, favorecido, motivo}]


#: Status da linha que a tela "Pagamentos do dia" liberou e que as regras de
#: sempre dariam como APTO (valor simbólico, fornecedor só com reembolso…).
#: Começa com "ATENÇÃO" de propósito: nasce DESMARCADA na janela de
#: confirmação e na remessa CNAB (`remessa_dia.Candidato.apto` só aceita
#: "APTO…"), e quem quiser pagar marca à mão. Liberar não é aprovar.
STATUS_LIBERADO = "ATENÇÃO — liberado na tela do dia"
#: O lançamento mudou no ERP entre a lista e o fim da leitura dos anexos
#: (`leitura_do_dia.alterados_durante_a_leitura`, dono, 06/11/2026): a linha
#: juntaria o valor/vencimento de um momento com o arquivo de outro.
STATUS_ALTERADO_NA_LEITURA = "ATENÇÃO — alterado durante a leitura"
#: O anexo lido por OCR traz UM valor, diferente do lançamento (26/11/2026). Em
#: nota escrita à mão é um pedaço (uma linha do meio, um rabisco) e não prova
#: divergência; num recibo escaneado pode ser o valor de verdade. Nem
#: "documento não bate" nem APTO: desmarcada na remessa e "Olhe" no HTML.
STATUS_OCR_DIFERENTE = "ATENÇÃO — valor lido por OCR diferente"
PECA_OCR_DIFERENTE = "valor ? (OCR leu só"


def _leitura_ia_do_item(item, files, leituras_ia, oc, doc_favorecido=""):
    """`ia_do_dia` importa este módulo: o import mora aqui dentro."""
    if not leituras_ia:
        return None
    from . import ia_do_dia
    return ia_do_dia.leitura_do_item(item, files, leituras_ia, oc=oc,
                                     doc_favorecido=doc_favorecido)


def montar_registros(lancamentos, anexos: dict, overviews: dict, textos: dict,
                     incluir=(), excluir=(), pix_reembolso=None,
                     urls_ocr=(), regras_fornecedor=None,
                     ids_nao_confirmados=(), participantes=None,
                     cadastro_reembolso=None, anexos_nao_lidos=(),
                     qr_pix=None, titulos_nao_lidos=(),
                     ids_liberados=(), alterados_na_leitura=(),
                     contas_escolhidas=None, leituras_ia=None) -> Resultado:
    """Transforma lançamentos do ERP em linhas de planilha.

    `anexos`             {tradePayableId: [anexo]}
    `overviews`          {installmentId: overview}
    `textos`             {downloadUrl: texto do PDF} — vazio pula o cruzamento
    `urls_ocr`           quais desses textos vieram de OCR (leitura duvidosa,
                         que só é aceita depois de conferir DV e valor)
    `regras_fornecedor`  cadastro de `regras_pagamento.carregar_fornecedores`
    `ids_nao_confirmados` lançamentos que a pessoa desmarcou na janela de
                         confirmação — saem com motivo, não em silêncio
    `participantes`      `{nome normalizado: CPF/CNPJ}` do cadastro de
                         Contatos do ERP. Serve para descobrir o documento de
                         quem recebe um REEMBOLSO; o documento do fornecedor
                         continua sendo resolvido na remessa
    `cadastro_reembolso` o `reembolso.carregar()` do arquivo local
    `anexos_nao_lidos`   `downloadUrl` dos anexos que deviam ter sido lidos e
                         não foram (download que falhou). A linha cujo título
                         tem um deles sai "ATENÇÃO — anexo não lido": a forma
                         de pagar dela foi decidida sem o documento
    `qr_pix`             `{downloadUrl: [Pix copia-e-cola]}` lidos dos QR Codes
                         dos anexos (`qr_pix.ler`). Vazio, nada muda: é o
                         comportamento de antes da leitura do QR
    `ids_liberados`      lançamentos que a tela "Pagamentos do dia" liberou
                         com motivo, na nuvem; saem dos omitidos com o
                         bloqueio em `bloqueio_liberado`; vazio = como sempre.
                         Desmarcado (`ids_nao_confirmados`) continua ganhando.
                         Liberado que seria APTO sai `STATUS_LIBERADO`, para
                         nunca nascer marcado na confirmação nem na remessa
    `alterados_na_leitura` ids de lançamentos que mudaram no ERP enquanto os
                         anexos eram lidos: saem `STATUS_ALTERADO_NA_LEITURA`
                         (vazio = como sempre; só a `leitura_do_dia` passa)
    `leituras_ia`        `{downloadUrl: leitura}` de `ia_do_dia` (anexo escrito
                         à mão que o OCR não leu). A linha ganha
                         `registro["leitura_ia"]`; quem classifica é o
                         `nivel.py`. Vazio = como sempre
    """
    pix_reembolso = pix_reembolso or {}
    regras_forn = regras_fornecedor or {}
    ids_nao_confirmados = {str(i) for i in ids_nao_confirmados}
    ids_liberados = {str(i) for i in (ids_liberados or ())}
    anexos_nao_lidos = set(anexos_nao_lidos or ())
    titulos_nao_lidos = {str(t) for t in (titulos_nao_lidos or ())}
    alterados_na_leitura = {str(i) for i in (alterados_na_leitura or ())}
    registros, omitidos = defaultdict(list), []

    for ordem, item in enumerate(lancamentos):
        conta = nome_da_conta(item)
        files = anexos.get(str(item.get("tradePayableId"))) or []
        overview = overviews.get(str(item.get("id"))) or {}
        coment = comentario_do(overview)
        cls = classificar_anexos(files)
        tipo = tipo_de_pagamento(item, files)
        pago_para = (item.get("paidToBankAccount") or "").strip()
        valor = valor_do_item(item)
        favorecido = (item.get("paidTo") or "").strip()

        # Conta fora do recorte. Era o ÚLTIMO `continue` mudo do módulo, e o
        # único que não alimentava `omitidos` — a linha sumia sem motivo,
        # contrariando o "omitir não é apagar" que rege todo o resto daqui.
        # Pior: a aba mostra a conta "APENAS LANÇAMENTO/AJUSTE" desmarcada e
        # não escondida, então a pessoa PODE marcá-la; este filtro a apagava
        # assim mesmo, e descobrir isso dependia de sentir falta do pagamento
        # — o que só acontece depois do vencimento.
        # O preço de sair daqui e não lá em cima é calcular seis campos para
        # uma linha que não entra; todos são leitura de dicionário, sem rede.
        # `contas_escolhidas` (aba PF, 12/11/2026): as contas que o dono
        # MARCOU entram, inclusive a "APENAS LANÇAMENTO", que o
        # `CONTAS_IGNORAR` tiraria — é nela que os títulos de PF moram.
        if (chave(conta) not in contas_escolhidas if contas_escolhidas is not None
                else not conta_entra(conta, incluir, excluir)):
            omitidos.append({
                "conta": conta, "tipo": tipo, "valor": valor,
                "descricao": monta_descricao(item, files, coment, overview,
                                             textos=textos),
                "favorecido": favorecido,
                "motivo": "conta fora do recorte — regra de conta ignorada "
                          "(APENAS LANÇAMENTO/AJUSTE, ERRADA) ou filtro de "
                          "contas da tela",
                # Para a janela "Confirmar o que entra" (`confirmacao.py`),
                # que NÃO lista esta linha: conta ignorada não é pendência a
                # corrigir no ERP. Uma chave, e não o começo do `motivo`,
                # porque texto de recado se reescreve sem ninguém lembrar de
                # quem casava por ele. O Excel lê só as chaves de sempre.
                "id": str(item.get("id") or ""),
                "fora_do_recorte": True})
            continue

        # Texto de FOTO lido por OCR (26/11/2026) prova pouco: o print do
        # pedido é escrito por quem pede, e o print de um Pix já enviado tem
        # o valor e o nome. Foto com texto de comprovante não entra; o que só
        # a foto prova fica marcado (`prova_pela_foto`) e o nível não passa
        # de "Olhe" (revisão de dinheiro).
        fotos_ocr = {f.get("downloadUrl") for f in files
                     if _e_imagem(f) and f.get("downloadUrl") in (urls_ocr or ())}
        do_anexo, sem_foto = [], []
        for f in files:
            url = f.get("downloadUrl") or ""
            t = textos.get(url)
            if not t:
                continue
            if url in fotos_ocr:
                if _PROVA_DE_PAGAMENTO.search(t) or _COMPROVANTE_FORTE.search(t):
                    continue
            else:
                sem_foto.append(t)
            do_anexo.append(t)
        prova_pela_foto = bool(len(do_anexo) > len(sem_foto) and (
            (_valor_nos_textos(valor_do_item(item), do_anexo)
             and not _valor_nos_textos(valor_do_item(item), sem_foto))
            or (fornecedor_nos_textos(item, do_anexo)
                and not fornecedor_nos_textos(item, sem_foto))))
        do_item = do_anexo + ([coment] if coment else [])
        # Fornecedor que emite por mais de um CNPJ e tem um só no cadastro
        # (`cnpj_livre` no regras_fornecedor.json, dono 14/10/2026): o CNPJ da
        # nota não é cruzado com o do cadastro — nem pela chave de acesso nem
        # pelo texto. O resto da conferência continua.
        livre = regras.cnpj_livre(favorecido, regras_forn)
        sem_ocr = [textos.get(f.get("downloadUrl") or "") for f in files
                   if (f.get("downloadUrl") or "") not in (urls_ocr or ())]
        conferencia, divergiu = (conferir_documento(item, files, do_item, overview,
                                                    textos_valor=do_anexo,
                                                    cruzar_cnpj=not livre,
                                                    textos_sem_ocr=sem_ocr)
                                 if textos else ("(não cruzado)", False))
        # CNPJ escrito no TEXTO da nota x documento do cadastro (dono,
        # 01/10/2026). Sem CNPJ no texto ou sem documento, não diz nada.
        # Foto lida por OCR não dá "CNPJ ✓" (revisão de dinheiro, 26/11/2026):
        # o CNPJ ✓ prova quem recebe e passaria por fora do `prova_pela_foto`.
        textos_sem_foto = ({u: t for u, t in textos.items() if u not in fotos_ocr}
                           if fotos_ocr else textos)
        cnpj_res, cnpj_txt = (conferir_cnpj_da_nota(
            favorecido, pago_para, participantes, files, textos_sem_foto)
            if textos and not livre else ("", ""))
        if cnpj_txt and "CNPJ" not in conferencia:
            conferencia = " · ".join(filter(None, [conferencia, cnpj_txt]))

        # A compra está documentada? É o que decide se um título sem boleto
        # anexado pode ser pago pela chave do cadastro (abaixo) ou se é ruído.
        # O documento que DECLARA reembolso conta: ele deixou de ser NF na
        # descrição (não é número de nota), mas continua sendo compra
        # documentada — sem esta linha, o título que antes era pago pela chave
        # do cadastro passaria a cair em NÃO ENTRARAM.
        nf = achar_doc(item, files, overview)
        oc = achar_oc(item, files, coment, overview)
        tem_nf_ou_oc = bool(oc or (nf and not regras.documento_e_a_oc(nf, oc))
                            or documento_declara_reembolso(item, overview))

        avisos, obs, chave_divergente = [], "", False
        #: O Pix copia-e-cola do QR Code do anexo. `qr_usado`: ele virou o
        #: dado de pagamento da linha; `pix_qr`: a linha segue pelo boleto e
        #: o QR vai junto, como segunda forma de pagar no HTML; `linha_da_guia`:
        #: a linha digitável que o QR substituiu (guia da prefeitura), que
        #: continua sendo a prova do valor e da arrecadação.
        qr_usado, pix_qr, linha_da_guia = False, "", ""
        #: Status ATENÇÃO que o QR pede (sem valor embutido, recebedor que não
        #: confere, título com pagamento anterior) — vazio quando nada falta.
        qr_alerta = ""
        #: O anexo de onde saiu a linha do boleto, e o único de onde o QR do
        #: boleto pode vir: QR de OUTRO anexo (fatura, orçamento) não paga o
        #: boleto registrado (revisão de dinheiro, 08/10/2026).
        anexo_da_linha, origem_qr = None, None
        #: O anexo de onde saiu a linha digitável (para autenticar o
        #: beneficiário); None quando a linha não saiu de anexo nenhum.
        anexo_do_boleto = None
        onde = None          # o anexo com boleto indeciso (ramo do boleto)
        obs_linha, n_boletos = "", 0
        #: Quem recebe, quando o anexo é um aviso "PAGAR PARA". Fica None nas
        #: outras linhas: ali quem recebe é o favorecido do lançamento, e não
        #: há nada a descobrir.
        pessoa = None
        #: Há um documento anexado do qual dá para tirar a forma de pagar à
        #: mão? Separa "o boleto veio como foto e o OCR não fechou" (fica na
        #: planilha, para alguém abrir e digitar) de "não veio boleto nenhum"
        #: (não fica: não há o que digitar, e a linha só custa conferência).
        tem_documento = False
        #: Há chave Pix no cadastro, só que "boleto ganha de Pix" a recusou
        #: por falta de NF/OC (abaixo): o MOTIVO_SEM_PAGAR genérico diz "nem
        #: chave Pix", que é falso aqui e contradiz o próprio aviso "Cadastro
        #: tem Pix" que a mesma linha mostra — foi o que confundiu quem
        #: conferia (dono, 22/09/2026). Separado de `tem_documento` porque o
        #: cadastro não é anexo: é dado do ERP, sem nada para abrir.
        pix_sem_documento = False
        #: A forma de pagar saiu da OBSERVAÇÃO (título sem boleto nem chave no
        #: cadastro). Força "PAGAR À MÃO" sem depender de a régua do texto
        #: reconhecer o redirecionamento: sem isto, observação com outro
        #: número no meio saía APTO e marcada na remessa (revisão de
        #: dinheiro, 14/10/2026).
        chave_da_observacao = False

        # Boleto que veio dentro de um PDF etiquetado como nota: a etiqueta não
        # o anuncia, mas ele existe, e "boleto ganha de Pix" vale igual —
        # pagar pela chave do cadastro deixaria o boleto registrado em aberto.
        # Vale até sem saber QUAL boleto: aí a linha vai para conferência.
        # Título já pago fica como está: ali não há o que decidir.
        venc_item = data_do_item(item)
        #: Boleto achado por CONTEÚDO dentro de outro anexo: ganha de tudo
        #: abaixo (sócio, autorização, regra do favorecido).
        boleto_escondido = False
        if tipo == "Pix" and cls != "PAGAR_PARA" and not item.get("paid"):
            escondida, onde = linha_em_outro_anexo(files, textos, valor, urls_ocr,
                                                   vencimento=venc_item)
            if escondida or onde:
                tipo, boleto_escondido = "Boleto", True

        # Pedidos do dono de 22/10/2026, os dois em falha FECHADA: sem certeza,
        # a linha segue o caminho de sempre (e o alarme de sempre).
        # - `socio`: o documento diz "REEMBOLSO <pessoa>" e a pessoa está no
        #   cadastro local com a chave (`reembolso.socio_do_documento`) — o
        #   Pix vai para ELA, não para a loja do favorecido;
        # - `autorizado_por`: anexo "PAGAMENTO AUTORIZADO" (ou o favorecido
        #   com `pix_dos_dados_bancarios` no `regras_fornecedor.json`) — paga
        #   o Pix dos Dados Bancários do próprio lançamento.
        # Boleto em QUALQUER anexo ganha dos dois: o que se anuncia boleto, o
        # achado dentro da NF (`boleto_escondido`) e a linha digitável válida
        # em qualquer outro PDF. E a autorização só vale com todos os outros
        # anexos LIDOS com certeza (`_lido_com_certeza`): foto, PDF sem texto
        # ou lido só pelo OCR podem ser o boleto que não fechou — aí fica
        # ATENÇÃO, como antes (revisão de dinheiro de 22/10/2026, A1 e A2).
        socio, chave_socio, autorizado_por, chave_db = None, "", "", ""
        if not item.get("paid") and cls != "PAGAR_PARA":
            if (documento_declara_reembolso(item, overview)
                    and _sem_boleto(files, textos, valor, urls_ocr)):
                achado = reembolso.socio_do_documento(
                    quem_o_documento_diz_reembolsar(item, overview),
                    cadastro_reembolso or {})
                if achado:
                    socio, chave_socio = achado
            if socio is None and not boleto_escondido:
                autorizacoes = [f for f in files if eh_autorizacao(f, textos)]
                pela_regra = regras.pix_dos_dados_bancarios(favorecido, regras_forn)
                if autorizacoes or pela_regra:
                    # A autorização não é boleto: o que sobra é que decide —
                    # inteiro, também na regra do favorecido (dono: "para essa
                    # sempre autorizar" não quer dizer pagar boleto em dobro).
                    outros = [f for f in files if f not in autorizacoes]
                    chave_db = chave_dos_dados_bancarios(pago_para)
                    if (chave_db and _sem_boleto(outros, textos, valor, urls_ocr)
                            and all(_lido_com_certeza(f, textos, urls_ocr)
                                    for f in outros)):
                        autorizado_por = ("anexo" if autorizacoes
                                          else "regra do favorecido")

        # A observação manda (dono, 11/12/2026): chave escrita com ordem de
        # pagar/reembolsar, ou "pagar via Pix" com a chave do cadastro. Vale
        # por cima do boleto e do cadastro; o aviso "PAGAR PARA" anexado
        # continua na frente (é o papel de quem pede, com a chave dele).
        ordem_obs, nome_ordem, via_pix_obs = "", "", False
        if not item.get("paid") and cls != "PAGAR_PARA":
            ordem_obs = ordem_da_observacao(coment, valor)
            if ordem_obs:
                nome_ordem = nome_da_ordem(coment, ordem_obs)
            elif (observacao_manda_pix_do_cadastro(coment)
                  and socio is None and not autorizado_por):
                cand = extrair_chave_pix(pago_para) if pago_para else ""
                via_pix_obs = parece_chave_pix(cand)

        if cls == "PAGAR_PARA":
            tipo = "Pix"
            tem_documento = True
            do_aviso = chave_pix_do_aviso(files, textos, urls_ocr)
            do_mapa = pix_do_reembolso(files, item, pix_reembolso)
            # A chave do LANÇAMENTO só é olhada quando o favorecido pode ser a
            # própria pessoa do aviso (nos Contatos com CPF — falha fechada).
            # Nas outras linhas ela é a chave do fornecedor, e pagá-la é pagar
            # a loja de novo em vez de devolver o dinheiro a quem comprou — a
            # regra de sempre deste ramo. E mesmo ali ela só CONFIRMA a do
            # aviso ou a do cadastro local: sozinha, pode ser a chave da
            # HOMÔNIMA que o título escolheu, e aí não paga ninguém (abaixo).
            # CNPJ nunca: reembolso é para pessoa.
            do_lancamento = ""
            if pago_para and reembolso.pessoa_e_o_favorecido(files, favorecido,
                                                             participantes):
                candidata = extrair_chave_pix(pago_para)
                if (parece_chave_pix(candidata)
                        and regras.tipo_de_chave_pix(pago_para) in (
                            regras.CHAVE_CPF, regras.CHAVE_TELEFONE,
                            regras.CHAVE_EMAIL, regras.CHAVE_ALEATORIA)
                        and len(regras.documento_valido(candidata)) != 14):
                    do_lancamento = candidata
            confere = " (confere com a do lançamento)" if do_lancamento else ""
            if do_aviso and do_mapa and not mesma_chave(do_aviso, do_mapa):
                dados, chave_divergente = do_aviso, True
                obs = (f"Reembolso — a chave do AVISO ({do_aviso}) difere da "
                       f"cadastrada ({do_mapa}); confirmar antes de pagar")
            elif do_aviso and do_lancamento and not mesma_chave(do_aviso, do_lancamento):
                dados, chave_divergente = do_aviso, True
                obs = (f"Reembolso — a chave do AVISO ({do_aviso}) difere da do "
                       f"lançamento ({do_lancamento}), cujo favorecido é a própria "
                       "pessoa; confirmar antes de pagar")
            elif do_aviso:
                dados = do_aviso
                obs = ("Reembolso — chave lida do próprio aviso, NÃO o pix do "
                       f"cadastro{confere}")
            elif do_mapa and do_lancamento and not mesma_chave(do_mapa, do_lancamento):
                dados, chave_divergente = do_mapa, True
                obs = (f"Reembolso — a chave CADASTRADA ({do_mapa}) difere da do "
                       f"lançamento ({do_lancamento}), cujo favorecido é a própria "
                       "pessoa; confirmar antes de pagar")
            elif do_mapa:
                dados = do_mapa
                obs = f"Reembolso — pagar a chave do aviso, NÃO o pix do cadastro{confere}"
            elif do_lancamento:
                # Fica VISÍVEL na obs e fora dos dados: sem chave, a linha sai
                # em ATENÇÃO, o "Copiar" do HTML não a entrega pronta e a
                # remessa recusa (MOTIVO_SEM_CHAVE) — quem paga à mão confere
                # antes. Nos dados, com a identidade saindo do título, seria o
                # "PAGAR PARA FULANA" pago à homônima sem ninguém olhar.
                dados = ""
                obs = (f"Reembolso para '{nome_do_reembolso(files) or '?'}' — o "
                       f"lançamento traz a chave {do_lancamento}, do cadastro do "
                       f"favorecido ({favorecido}), não confirmada pelo aviso "
                       "nem pelo cadastro local; conferir de quem é antes de pagar")
            else:
                dados = ""
                obs = (f"Reembolso para '{nome_do_reembolso(files) or '?'}' — chave não "
                       "cadastrada; abrir o aviso")

            # Quem recebe. Até aqui só se descobriu POR ONDE o dinheiro sai (a
            # chave); isto descobre PARA QUEM, que é o que o segmento B tem de
            # declarar. A chave entra como conferente, nunca como fonte.
            pessoa = reembolso.identificar(files, textos, participantes,
                                           cadastro_reembolso, dados,
                                           favorecido=favorecido,
                                           urls_ocr=urls_ocr)
            if pessoa.resolvida:
                avisos.append(f"Reembolso para {pessoa.nome} "
                              f"(documento: {pessoa.origem})")
            elif pessoa.impedimento:
                avisos.append(pessoa.impedimento)
        elif ordem_obs:
            # A observação ganha do sócio e da autorização: a linha deixa de
            # ser "reembolso de sócio" ou "paga pela autorização" (revisão de
            # dinheiro, 11/12/2026), senão o status e o nível mentiriam.
            socio, autorizado_por = None, ""
            if tipo != "Pix" and files:
                avisos.append("O título veio como BOLETO, mas a observação manda "
                              "pagar por Pix: NÃO pagar o boleto")
            tipo, dados, tem_documento, onde = "Pix", ordem_obs, True, None
            chave_da_observacao = True
            obs = ("A observação manda pagar por Pix"
                   + (f" a {nome_ordem}" if nome_ordem else "")
                   + " — chave da observação, NÃO o boleto nem o cadastro")
        elif via_pix_obs:
            if tipo != "Pix" and files:
                avisos.append("O título veio como BOLETO, mas a observação manda "
                              "pagar por Pix: NÃO pagar o boleto")
            tipo, dados, tem_documento, onde = "Pix", extrair_chave_pix(pago_para), True, None
            # À mão, como toda forma de pagar tirada da observação: fora da
            # remessa e com o Copiar travado (revisão de dinheiro, 11/12/2026).
            chave_da_observacao = True
            obs = "A observação manda pagar por Pix — chave do cadastro"
        elif socio is not None:
            tipo, dados, tem_documento, onde = "Pix", chave_socio, True, None
            pessoa = socio
            obs = f"reembolso a {socio.nome} — chave do cadastro"
        elif autorizado_por:
            tipo, dados, tem_documento, onde = "Pix", chave_db, True, None
            obs = (f"pagamento autorizado ({autorizado_por}) — Pix dos dados "
                   "bancários do lançamento")
        elif tipo == "Pix":
            dados = extrair_chave_pix(pago_para) if pago_para else ""
            if not parece_chave_pix(dados):
                # O cadastro às vezes traz um recado ("VER COMENTÁRIO DA
                # SOLICITAÇÃO") no lugar da chave — a chave está na observação.
                do_comentario = chave_pix_do_comentario(coment)
                if do_comentario:
                    if dados:
                        avisos.append(f"Cadastro dizia: {dados}")
                    dados = do_comentario
                    avisos.append("Chave/copia-e-cola veio da observação do lançamento.")
                else:
                    dados, obs = "", "Pix sem chave no cadastro — buscar no ERP"
                    # O QR Code anexado é por onde se paga. Lido e conferido
                    # (`pix_do_qr`: é Pix, o CRC fecha, o valor é o do
                    # lançamento), ele É o dado de pagamento — o copia-e-cola
                    # pronto para o HTML (dono, 08/10/2026). A remessa recusa
                    # o copia-e-cola (`remessa_dia.MOTIVO_COPIA_COLA`): é
                    # pagamento à mão, como antes, só que sem digitar nada.
                    do_qr = pix_do_qr(files, textos, qr_pix, valor)
                    if do_qr.codigo:
                        dados, tem_documento, qr_usado = do_qr.codigo, True, True
                        obs = _obs_pix_do_qr(do_qr, valor)
                        nome_qr = qr_pix_mod.recebedor(do_qr.codigo)
                        if do_qr.sem_valor:
                            qr_alerta = "ATENÇÃO — QR Code sem valor"
                        elif not recebedor_confere(nome_qr, favorecido):
                            qr_alerta = "ATENÇÃO — conferir quem recebe o QR"
                            avisos.append(f"O QR Code é de '{nome_qr or '?'}', e o "
                                          f"favorecido é '{favorecido or '?'}'")
                    else:
                        # Sem QR legível, a linha fica como o boleto em imagem
                        # fica, dizendo em qual anexo procurar.
                        pagar_por = anexo_para_pagar_a_mao(files, textos)
                        if pagar_por is not None:
                            tem_documento = True
                            obs = _obs_pagar_pelo_anexo(pagar_por)
                        if do_qr.aviso:
                            avisos.append(do_qr.aviso)
        else:
            pdf = escolher_pdf_do_boleto(files)
            url_pdf = (pdf or {}).get("downloadUrl") or ""
            texto_pdf = textos.get(url_pdf) or ""
            tem_documento = bool(pdf)
            obs_linha, n_boletos = "", 0
            # Parcelas do mesmo título dividem os anexos (os anexos são do
            # TÍTULO). Havendo mais de uma linha válida entre TODOS os PDFs,
            # a "primeira do primeiro PDF" entregaria a mesma linha a todas as
            # parcelas: só valor + vencimento escolhem, e sem decidir a linha
            # fica vazia para conferir (dono, 01/10/2026).
            todas = _linhas_dos_anexos(files, textos, valor, urls_ocr)
            if len(todas) > 1:
                decidida = _desempatar_linhas(todas, valor, venc_item)
                if decidida:
                    dados, anexo_da_linha = decidida[0], decidida[1]
                else:
                    dados, n_boletos = "", len(todas)
            elif url_pdf in urls_ocr:
                # Texto de OCR NUNCA passa pelo extrator solto: ali um "8"
                # lido como "B" viraria linha digitável de mentira, com cara
                # de verdade. Quem lê OCR é quem também confere DV e valor.
                dados = ocr_boleto.achar_linha_digitavel(texto_pdf, valor)
                if dados:
                    avisos.append("Linha digitável lida por OCR — dígito verificador "
                                  "e valor conferem com o lançamento.")
            else:
                dados = extrair_linha_digitavel(texto_pdf)
                # O caminho "por texto" também confere DV e prova de
                # pagamento: 47 dígitos soltos ("protocolo 1111…") não são
                # boleto, e o texto de comprovante traz a linha de boleto JÁ
                # PAGO (dono, 01/10/2026).
                if dados and _COMPROVANTE_FORTE.search(texto_pdf):
                    dados = ""
                    obs_linha = ("O anexo é comprovante de pagamento — a linha "
                                 "dele é de boleto já pago; buscar o boleto")
                elif dados and not ocr_boleto.valida(dados):
                    dados = ""
                    obs_linha = ("Linha digitável do anexo não fecha o dígito "
                                 "verificador — preencher manual")
            onde = None
            if n_boletos:
                tem_documento = True
                obs = (f"Há {n_boletos} boletos no título, não dá para saber qual "
                       "é desta parcela — conferir antes de pagar")
            elif not dados:
                escondida, onde = linha_em_outro_anexo(files, textos, valor, urls_ocr,
                                                       ignorar=url_pdf,
                                                       vencimento=venc_item)
                if escondida:
                    # Fornecedor que junta nota e boleto num único PDF é
                    # prática comum e deliberada da equipe: separar os dois
                    # arriscaria anexar o boleto errado a outro lançamento.
                    # Deixou de ser motivo de "conferir a linha" a cada
                    # título (dono, 22/09/2026) — o DV e o valor já
                    # validaram a linha antes de chegar aqui, dentro de
                    # `linha_em_outro_anexo`.
                    dados, tem_documento, anexo_da_linha = escondida, True, onde
            # De onde o QR do boleto pode vir: do anexo da linha ou, sem
            # linha, do PDF que se ANUNCIA boleto — nunca do comprovante, e
            # nunca do PDF "neutro" que só virou o do boleto por ser o único
            # (um orçamento com QR estático pagaria antes do boleto chegar).
            if dados:
                origem_qr = anexo_da_linha or pdf
                anexo_do_boleto = origem_qr
            elif (pdf and _E_BOLETO.search(_rotulo(pdf))
                  and not obs_linha.startswith("O anexo é comprovante")):
                origem_qr = pdf
            if not dados and not n_boletos:
                do_cadastro = extrair_chave_pix(pago_para) if pago_para else ""
                if onde:
                    # Há boleto, só não se sabe qual: o Pix do cadastro não
                    # entra, porque boleto existente continua ganhando.
                    tem_documento = True
                    obs = (f"Há boleto dentro do anexo '{(onde.get('filename') or '').strip()}', "
                           "mas não dá para saber qual é o deste lançamento — "
                           "conferir antes de pagar")
                elif pdf:
                    obs = obs_linha or ("Boleto em imagem e o OCR não fechou — preencher manual"
                                        if url_pdf in urls_ocr else
                                        "Boleto em imagem — preencher manual")
                elif (parece_chave_pix(do_cadastro) and tem_nf_ou_oc
                      and _neutros_nao_lidos(files, textos, urls_ocr)):
                    # Dois ou mais PDFs neutros e algum NÃO LIDO com certeza
                    # (sem texto, ou só OCR que não fechou): ele pode ser o
                    # boleto escaneado. O Pix do cadastro saía APTO e marcado
                    # na remessa, e o boleto ficava em aberto — pagamento em
                    # dobro (re-revisão de dinheiro, 22/10/2026). Fica sem
                    # dado de pagamento ("ATENÇÃO — sem dados de pgto"), na
                    # planilha, para alguém abrir o anexo.
                    tem_documento = True
                    nomes = ", ".join(
                        f"'{(f.get('filename') or '?').strip()}'"
                        for f in _neutros_nao_lidos(files, textos, urls_ocr))
                    obs = (f"anexo não lido — pode ser boleto: {nomes}; abrir no "
                           "ERP antes de pagar (sem boleto, o cadastro tem chave Pix)")
                elif parece_chave_pix(do_cadastro) and tem_nf_ou_oc:
                    # Sem boleto anexado, a regra "boleto ganha de Pix" não
                    # tem premissa: não há boleto para ganhar. Havendo NF ou
                    # OC, a compra está documentada e o Pix do cadastro é a
                    # forma de pagar. Sem NF nem OC, a linha não entra.
                    tipo, dados = "Pix", do_cadastro
                    obs = "Sem boleto anexado — pagar pela chave Pix do cadastro"
                elif chave_unica_da_observacao(coment) and tem_nf_ou_oc:
                    # A observação traz a chave ("PAGAR PARA <empresa> PIX:
                    # <cnpj>", "REEMBOLSAR <pessoa> PIX: <cpf>") e o título
                    # não tem boleto nem chave no cadastro — o caso do título
                    # desmembrado em dois destinos (dono, 14/10/2026). Até
                    # aqui ia para NÃO ENTRARAM como "sem forma de pagar",
                    # com a forma de pagar escrita na própria observação. A
                    # linha sai "ATENÇÃO — pagar à mão" (`precisa_de_olhar_
                    # humano`, abaixo): quem confere lê a observação.
                    tipo, dados = "Pix", chave_unica_da_observacao(coment)
                    obs = "Sem boleto anexado — pagar pela chave Pix da observação"
                    chave_da_observacao = True
                elif (foto := foto_do_boleto(files, textos)) is not None:
                    # Boleto que só veio em FOTO (a fatura em papel
                    # fotografada, dono, 18/12/2026): ia para NÃO ENTRARAM
                    # como "sem forma de pagar" todo dia, desde o vencimento.
                    # A linha da foto não se confia (OCR), então não vira
                    # dado de pagamento: a linha fica "ATENÇÃO — sem dados de
                    # pgto", sem Copiar, e a Obs diz em qual anexo pagar.
                    tem_documento = True
                    obs = _obs_boleto_em_foto(foto)
                else:
                    obs = "Nenhum anexo de boleto — conferir no ERP"
                    # A MESMA régua do aviso "Cadastro tem Pix (…)" logo
                    # abaixo (`pix|chave` no texto cru do cadastro): sem ela,
                    # uma TED escrita à mão ("BANCO 001 AG 1234 CC 5678-9",
                    # que também tem dígito) virava "há chave Pix no
                    # cadastro" — uma mentira nova no lugar da antiga, porque
                    # aquele aviso nunca aparece para confirmar (revisão de
                    # dinheiro, achado a, 22/09/2026).
                    pix_sem_documento = bool(
                        re.search(r"pix|chave", pago_para, re.I)
                        and parece_chave_pix(do_cadastro))

        # O QR Code Pix impresso no boleto (dono, 08/10/2026: "sempre ler o
        # QR Code do Pix no boleto e trazer ele, sempre"). Três desfechos:
        # - guia da PREFEITURA DE GOIÂNIA (fora reembolso): paga-se pelo Pix
        #   do QR, por padrão — a linha da guia fica como prova do valor;
        # - boleto sem linha legível: o QR do mesmo documento é a forma de
        #   pagar, em vez de "preencher manual";
        # - qualquer outro boleto: segue pelo boleto, e o QR vai junto para o
        #   botão "Copiar Pix" do HTML.
        # Com vários boletos no título (`n_boletos`, `onde`) nada muda: o
        # QR não resolve a dúvida de QUAL parcela é esta.
        if (tipo == "Boleto" and cls != "PAGAR_PARA" and not item.get("paid")
                and not n_boletos and not (onde and not dados)
                and origem_qr is not None):
            do_qr = pix_do_qr([origem_qr], textos, qr_pix, valor)
            if do_qr.codigo:
                linha_ok = bool(dados) and ocr_boleto.confere_valor(dados, valor)
                prefeitura = (e_prefeitura_de_goiania(
                                  favorecido, qr_pix_mod.recebedor(do_qr.codigo))
                              and not documento_declara_reembolso(item, overview))
                if prefeitura and (not do_qr.sem_valor or linha_ok or not dados):
                    tipo, linha_da_guia, dados = "Pix", dados, do_qr.codigo
                    tem_documento, qr_usado = True, True
                    obs = _obs_pix_do_qr(do_qr, valor, prefeitura=True)
                    if do_qr.sem_valor and not linha_ok:
                        qr_alerta = "ATENÇÃO — QR Code sem valor"
                elif not dados:
                    tipo, dados, tem_documento, qr_usado = "Pix", do_qr.codigo, True, True
                    if do_qr.sem_valor:
                        qr_alerta = "ATENÇÃO — QR Code sem valor"
                    obs = " · ".join(filter(None, [
                        _obs_pix_do_qr(do_qr, valor),
                        "a linha digitável do boleto não foi lida"]))
                else:
                    pix_qr = do_qr.codigo
                    avisos.append('O boleto também tem QR Code Pix — '
                                  '"Copiar Pix" no HTML')
            elif do_qr.aviso:
                avisos.append(do_qr.aviso)

        # Depois de resolver a forma de pagar, e não antes: quando a linha
        # acabou virando Pix por falta de boleto, mandar "pagar o boleto"
        # seria mandar pagar um documento que não existe.
        if tipo == "Boleto" and re.search(r"pix|chave", pago_para, re.I) and cls != "PAGAR_PARA":
            avisos.append(f"Cadastro tem Pix ({extrair_chave_pix(pago_para)}), "
                          "mas o título veio com BOLETO — pagar o boleto.")

        # O código de barras é conferido por dígito verificador e carrega o
        # valor: quando ele discorda do lançamento, quem erra é o lançamento.
        # Vale para a linha que veio do PDF com texto, não só para a do OCR —
        # a do OCR já nasceu conferida contra o valor (`linha_confiavel`).
        # A guia que virou Pix continua dizendo o valor pela linha dela.
        linha_doc = linha_da_guia or dados
        valor_documento = (ocr_boleto.valor_da_linha(linha_doc)
                           if linha_doc and ocr_boleto.valida(linha_doc) else None)
        # Título quitado em vezes: o boleto é do valor CHEIO e o lançamento
        # traz só o que falta. Sem somar o que já foi pago, toda segunda
        # parcela com boleto anexado viraria alarme de divergência.
        ja_pago = ja_pago_do_item(item)
        parcial = regras.pagamento_parcial(valor, ja_pago, valor_documento)
        valor_diverge = not parcial and regras.documento_contradiz_valor(
            valor, valor_documento)
        if parcial:
            avisos.append(f"Pagamento parcial: o boleto é de {brl(valor_documento)}, "
                          f"já foram pagos {brl(ja_pago)} e faltam {brl(valor)} — "
                          "boleto não se paga pela metade.")
        elif valor_diverge:
            avisos.append(f"Boleto diz {brl(valor_documento)} e o lançamento "
                          f"diz {brl(valor)} — conferir ANTES de pagar.")

        # Tipo da chave Pix: o ERP não tem o campo, e sem ele CPF e celular
        # são os mesmos onze dígitos. Só avisa quando HÁ chave e o tipo não
        # dá para saber — nas outras não há o que perguntar.
        if (tipo == "Pix" and not qr_usado
                and regras.chave_pix_ambigua(
                    dados if socio is not None else (pago_para or dados), dados)):
            avisos.append("Chave Pix sem tipo declarado — confirmar se é CPF, "
                          "celular ou aleatória.")

        # O favorecido do lançamento é o FORNECEDOR; a observação às vezes
        # manda pagar parte a OUTRA pessoa, com a chave dela. Enquanto quem
        # paga é gente, basta a observação aparecer na coluna Obs. Este aviso
        # existe para a remessa, onde ninguém lê: linha marcada aqui não pode
        # ser paga automaticamente.
        # A observação que só repete a chave que esta linha vai pagar (UMA
        # chave, a mesma) não manda pagar outra pessoa (dono, 26/11/2026).
        # A chave paga tem de ter vindo do CADASTRO: quando o cadastro está
        # vazio a linha paga a chave da própria observação, e ela "conferiria
        # consigo mesma" (revisão de dinheiro, 26/11/2026).
        chave_obs = chave_unica_da_observacao(coment)
        do_cadastro_pix = extrair_chave_pix(pago_para) if pago_para else ""
        chave_e_a_paga = bool(tipo == "Pix" and dados and chave_obs
                              and not chave_da_observacao and not qr_usado
                              and parece_chave_pix(do_cadastro_pix)
                              and mesma_chave(chave_obs, do_cadastro_pix)
                              and mesma_chave(chave_obs, dados))
        olhar = regras.precisa_de_olhar_humano(coment, favorecido, regras_forn,
                                               chave_e_a_paga=chave_e_a_paga)
        if via_pix_obs and not olhar:
            olhar = "a observação manda pagar por Pix (chave do cadastro, não o boleto)"
        if chave_da_observacao and not olhar:
            olhar = "a chave Pix veio da observação do lançamento"
        if olhar:
            avisos.append(f"PAGAR À MÃO — {olhar}.")
        # Pix copia-e-cola escrito na observação (dono, 27/11/2026: "transformar
        # esse código em QR code" — a guia do cartório). O HTML das PF o mostra
        # como QR só com isto preenchido: UM código na observação, a linha não
        # paga pelo QR de anexo, o fornecedor não é "confirmar sempre" e, tirado
        # o código, a observação não manda pagar mais ninguém (revisão de
        # dinheiro, 27/11/2026). Valor e nome do código o HTML confere.
        pix_da_observacao = ""
        if tipo == "Pix" and olhar and not qr_usado:
            codigos_obs = qr_pix_mod.codigos_no_texto(coment)
            if (len(codigos_obs) == 1
                    and not regras.regra_do_fornecedor(favorecido, regras_forn).get(
                        "confirmar_sempre")
                    and not regras.observacao_redireciona_pagamento(
                        coment.replace(codigos_obs[0], " "))):
                pix_da_observacao = codigos_obs[0]

        if observacao_relevante(coment, linha_doc):
            avisos.append(f"Observação do lançamento: {coment[:220]}")
        obs = " · ".join(filter(None, [obs] + avisos))

        # Ficha de arrecadação: usada por `monta_descricao` para não rotular
        # de "NF" um documento que não é nota fiscal — a mesma régua que
        # decide o rótulo "ARRECADAÇÃO" em `confirmacao.py` e o
        # `Candidato.arrecadacao` da remessa, uma casa só.
        arrecadacao_fiscal = ((tipo == "Boleto" and bool(dados)
                               and ocr_boleto.eh_arrecadacao(dados))
                              or (bool(linha_da_guia)
                                  and ocr_boleto.eh_arrecadacao(linha_da_guia)))
        descricao = monta_descricao(item, files, coment, overview,
                                    arrecadacao=arrecadacao_fiscal,
                                    textos=textos)

        # Já pago é informação, não pagamento: as regras de omissão não valem
        # ali. Uma linha "JÁ PAGO" sem forma de pagar é o normal, não um erro.
        motivo, liberado_de = "", ""
        if not item.get("paid"):
            if str(item.get("id")) in ids_nao_confirmados:
                motivo = regras.MOTIVO_NAO_CONFIRMADO
            elif not files and str(item.get("tradePayableId")) in titulos_nao_lidos:
                # A LISTA de anexos falhou (rede): não se sabe se há anexo, e
                # "sem anexo" seria motivo falso (revisão de dinheiro).
                motivo = regras.MOTIVO_ANEXOS_NAO_LIDOS
            elif not files:
                # "Sem anexo, sem pagamento" (dono, 14/10/2026): a chave Pix
                # do cadastro não basta. Antes a linha entrava em "ATENÇÃO —
                # sem anexo", vermelha, e só custava conferência.
                motivo = regras.MOTIVO_SEM_ANEXO
            else:
                motivo = regras.motivo_omissao(valor, favorecido, dados,
                                               tem_documento, regras_forn,
                                               valor_documento=valor_documento,
                                               pix_sem_documento=pix_sem_documento,
                                               tem_reembolso=(
                    cls == "PAGAR_PARA" or socio is not None
                    or documento_declara_reembolso(item, overview)
                    or bool(quem_a_observacao_manda_pagar(coment))))
        if (motivo and motivo != regras.MOTIVO_NAO_CONFIRMADO
                and str(item.get("id")) in ids_liberados):
            # Liberado na tela do dia: o motivo não some, vai junto
            # (`bloqueio_liberado`) e a tela decide o status. Desmarcado
            # continua ganhando: desmarcar é a última palavra de quem confere.
            liberado_de, motivo = motivo, ""
        if motivo:
            omitidos.append({"conta": conta, "tipo": tipo, "valor": valor,
                             "descricao": descricao, "favorecido": favorecido,
                             "motivo": motivo,
                             # O que a janela "Confirmar o que entra" mostra
                             # do NÃO APTO, para o dono achar o título no ERP
                             # e corrigir antes de gerar: o id (de que
                             # lançamento é a linha), OC, centro de custo, o
                             # que se conseguiu apurar como forma de pagar e
                             # os avisos. A aba NÃO ENTRARAM não os lê.
                             "id": str(item.get("id") or ""),
                             "oc": oc, "centro_custo": centro_de_custo(item),
                             "dados": dados, "obs": obs,
                             "conferencia": conferencia})
            continue

        status = {"SEM_ANEXO": "ATENÇÃO — sem anexo",
                  "AUTORIZADO": "APTO (autorizado)",
                  "PAGAR_PARA": "APTO* (reembolso)"}.get(cls, "APTO")
        if socio is not None:
            # Reembolso como o do aviso: APTO*, e nasce desmarcado na remessa.
            status = "APTO* (reembolso)"
        if not dados:
            status = "ATENÇÃO — sem dados de pgto"
        # O documento diz REEMBOLSO e não há aviso "PAGAR PARA": o favorecido
        # é quem vendeu (a loja do cupom), e a chave é a do cadastro DELE — mas
        # o dinheiro pode ser de quem pagou do bolso. Até 14/09/2026 o único
        # sinal disso era o "NF REEMBOLSO FULANA" na descrição, que era
        # defeito e saiu; sem este alarme a linha ia APTA e MARCADA para a
        # remessa (`remessa_dia.preparar` só marca status "APTO…").
        # Não alarma quando o nome depois de REEMBOLSO é o PRÓPRIO favorecido,
        # pela régua do `reembolso.pessoa_e_o_favorecido` (nome igual ou começo
        # em fronteira de palavra, e CPF que fecha nos Contatos — sem Contatos,
        # falha fechada e alarma). A régua lê o nome de um aviso "PAGAR PARA",
        # então o nome do documento entra como um: usar a régua, e não uma
        # cópia dela. Vem ANTES do `divergiu`, para "documento não bate" — a
        # contradição concreta — ganhar do alarme; a Obs guarda os dois.
        if (cls != "PAGAR_PARA" and socio is None and not item.get("paid")
                and documento_declara_reembolso(item, overview)):
            quem = quem_o_documento_diz_reembolsar(item, overview)
            e_o_favorecido = bool(quem) and reembolso.pessoa_e_o_favorecido(
                [{"filename": f"PAGAR PARA {quem}"}], favorecido, participantes)
            if not e_o_favorecido:
                status = "ATENÇÃO — documento declara reembolso"
                obs = " · ".join(filter(None, [
                    f"o documento declara REEMBOLSO{' ' + quem if quem else ''}: "
                    "conferir se o favorecido é mesmo quem recebe", obs]))
        # Anexo que devia ser lido e não baixou: a forma de pagar desta linha
        # saiu SEM ele. NF e boleto no mesmo PDF, sem o texto, viram o Pix do
        # cadastro — APTO, verde e marcado para a remessa, e o boleto pago de
        # novo. ATENÇÃO faz a remessa nascer desmarcada, e a Obs diz qual.
        nao_lidos = [f for f in files
                     if (f.get("downloadUrl") or "") in anexos_nao_lidos]
        if nao_lidos and not item.get("paid"):
            status = "ATENÇÃO — anexo não lido"
            nomes = ", ".join(f"'{(f.get('filename') or '?').strip()}'"
                              for f in nao_lidos)
            obs = " · ".join(filter(None, [
                f"anexo não lido: {nomes} — a forma de pagar desta linha foi "
                "decidida sem ele; abrir o anexo no ERP antes de pagar", obs]))
        # Alarmes novos (dono, 01/10/2026): o que a remessa já recusa
        # (`_impedimento`) e o HTML entregava pronto para colar. Entram sem
        # rebaixar um ATENÇÃO mais grave (só tomam o lugar de "sem anexo" e
        # "sem dados de pgto", que são o mais leve) e antes dos três de baixo,
        # que continuam ganhando. ATENÇÃO nasce DESMARCADO na remessa
        # (`remessa_dia.preparar` só marca status "APTO…").
        if cnpj_res == "diverge" and not item.get("paid"):
            obs = " · ".join(filter(None, [cnpj_txt, obs]))
        benef_res = ""
        # Só boleto de COBRANÇA: guia de arrecadação (DARF, DAS, IPTU, a da
        # prefeitura que sai pelo QR) não tem beneficiário com CNPJ, e o
        # "Razão Social" dela é o NOSSO (revisão de dinheiro, 09/11/2026).
        if (anexo_do_boleto and dados and not livre and not qr_usado
                and len(ocr_boleto.digitos(dados)) == 47
                and not ocr_boleto.eh_arrecadacao(dados)):
            texto_boleto = textos.get(anexo_do_boleto.get("downloadUrl") or "") or ""
            benef_res, benef_txt = conferir_beneficiario_do_boleto(
                texto_boleto, favorecido, pago_para, participantes, files, textos,
                aceitos=regras.beneficiarios_aceitos(favorecido, regras_forn))
            if benef_txt:
                conferencia = " · ".join(filter(None, [conferencia, benef_txt]))
            if benef_res == "diverge" and not item.get("paid"):
                obs = " · ".join(filter(None, [
                    benef_txt + " — o boleto pode ser de outra empresa; confirmar "
                    "com o fornecedor antes de pagar", obs]))
        novos = []
        if olhar:
            novos.append("ATENÇÃO — pagar à mão")
        if parcial:
            novos.append("ATENÇÃO — pagamento parcial")
        if n_boletos:
            novos.append("ATENÇÃO — vários boletos no título")
        if cnpj_res == "diverge":
            novos.append("ATENÇÃO — CNPJ da nota diferente do cadastro")
        if benef_res == "diverge":
            novos.append("ATENÇÃO — boleto de outra empresa")
        # O QR que virou o dado de pagamento num título que JÁ tem pagamento:
        # o QR estático continua anexado depois de pago, e aceita de novo.
        if qr_usado and ja_pago and not qr_alerta:
            qr_alerta = "ATENÇÃO — título já tem pagamento; o QR pode ser da parcela paga"
        if qr_alerta:
            novos.append(qr_alerta)
        if novos and not item.get("paid"):
            if (not status.startswith("ATENÇÃO")
                    or status in ("ATENÇÃO — sem anexo",
                                  "ATENÇÃO — sem dados de pgto")):
                status = novos[0]
        if divergiu:
            status = "ATENÇÃO — documento não bate"
        elif PECA_OCR_DIFERENTE in conferencia and status.startswith("APTO"):
            # A IA leu o TOTAL do mesmo papel e ele bate, com segunda prova
            # (dono, 26/11/2026: "tem que olhar o valor total"): o número que o
            # OCR pegou é um pedaço, e o status fica. O nível continua decidindo
            # (valor só pela IA fica em "Olhe", salvo o papel dividido confirmado).
            ia_lida = _leitura_ia_do_item(
                item, files, leituras_ia, oc,
                (participantes or {}).get(util.norm_espaco(favorecido)) or "")
            if not (ia_lida and ia_lida.get("estado") == "bate"):
                status = STATUS_OCR_DIFERENTE
        if str(item.get("id")) in alterados_na_leitura and not item.get("paid"):
            status = STATUS_ALTERADO_NA_LEITURA
            obs = " · ".join(filter(None, [
                "lançamento alterado no ERP durante a leitura (valor, vencimento ou "
                "dados de pagamento): busque de novo antes de pagar", obs]))
        if chave_divergente:
            status = "ATENÇÃO — chave do reembolso divergente"
        # Por último entre os alarmes: pagar o valor errado é o pior deles.
        if valor_diverge:
            status = "ATENÇÃO — valor do boleto diverge"
        if liberado_de and status.startswith("APTO"):
            # Só com `ids_liberados` preenchido: a Remessa nunca passa aqui.
            # Alarme que já era ATENÇÃO fica como está (é mais específico).
            status = STATUS_LIBERADO
        if item.get("paid"):
            # dateOfPayment as vezes vem em epoch (numero), e concatenar
            # numero com string levanta TypeError no meio do relatorio.
            _pago_em = para_data(item.get("dateOfPayment"))
            status = "JÁ PAGO em " + (f"{_pago_em:%d/%m/%Y}" if _pago_em
                                      else "?")

        registros[conta].append({
            "tipo": tipo, "dados": dados, "valor": valor,
            "descricao": descricao, "favorecido": favorecido,
            # O Pix do QR Code do boleto, quando a linha segue pelo boleto: o
            # HTML o oferece num segundo "Copiar". Vazio quando não há QR ou
            # quando o QR já é o próprio `dados`.
            "pix_qr": pix_qr,
            # A linha da guia que o Pix do QR substituiu: entra na checagem de
            # cobrança repetida do HTML, senão a mesma guia lida como Pix num
            # lançamento e como boleto no outro sairia duas vezes.
            "linha_da_guia": linha_da_guia,
            "status": status, "conferencia": conferencia, "obs": obs,
            # Para o nível da linha no HTML (`nivel.py`, 20/11/2026): o que só
            # se sabe aqui dentro. `fornecedor_no_anexo` olha só os anexos (a
            # observação do lançamento não prova quem recebe);
            # `reembolso_socio` separa o sócio do cadastro (chave com CPF
            # conferido) do aviso "PAGAR PARA" escrito por quem pede; e
            # `total_parcelas` deixa o título parcelado em "Não li" mesmo
            # quando ninguém leu o número da parcela (Remessa/Retorno).
            "fornecedor_no_anexo": bool(fornecedor_nos_textos(item, do_anexo)),
            "prova_pela_foto": prova_pela_foto,
            "reembolso_socio": socio is not None,
            # Autorização de pagamento (dono, 27/11/2026): quem a assinou e se
            # ela é o ÚNICO anexo. Só a autorização sozinha leva a linha a
            # "Pode pagar"; com outro papel ao lado, ele é conferido.
            "autorizado_por": (quem_autorizou(files, textos)
                               if cls == "AUTORIZADO" else []),
            "so_autorizacao": cls == "AUTORIZADO" and so_autorizacao(files, textos),
            # A linha paga pelo caminho da autorização: a chave dos Dados
            # Bancários passou pelas travas de 22/10 (`chave_dos_dados_bancarios`).
            "pago_pela_autorizacao": autorizado_por == "anexo",
            "pix_da_observacao": pix_da_observacao,
            # A linha paga a chave que a OBSERVAÇÃO manda (dono, 11/12/2026):
            # o HTML das PF monta o QR dela atrás do "Conferi" em vez de
            # bloquear como "pague à mão". Leva o nome escrito para o QR.
            "pix_pela_observacao": bool(ordem_obs) and not item.get("paid"),
            "nome_da_observacao": nome_ordem,
            # Leitura por IA do anexo escrito à mão (`ia_do_dia`): None quando
            # nenhum anexo desta linha foi para ela. Só o `nivel.py` e os HTML a leem.
            "leitura_ia": _leitura_ia_do_item(
                item, files, leituras_ia, oc,
                (participantes or {}).get(util.norm_espaco(favorecido)) or ""),
            "total_parcelas": _total_de_parcelas(item),
            # OC e centro de custo SEPARADOS, além de dentro da `descricao`.
            # A planilha continua lendo a descrição montada; quem precisa deles
            # em coluna é a conferência da remessa, e extraí-los de volta de
            # uma frase já formatada seria reparsear o que este módulo acabou
            # de escrever — a mesma armadilha que o cabeçalho do arquivo avisa.
            "oc": oc,
            "centro_custo": centro_de_custo(item),
            # As peças da descrição, soltas, para o HTML dos pagamentos montar a
            # descrição de colar no banco (limpa e no tamanho do banco) sem
            # reparsear a frase acima: `nf`, `oc_da_descricao`,
            # `descricao_lancamento` e `utilidade`.
            **partes_no_registro(item, files, coment, overview, textos),
            # A posição do lançamento na lista que chegou aqui. Os filtros do
            # passo 1 e a seleção de contas não reordenam nada, então é a
            # ordem em que a API devolveu — e `mc_api.listar_a_pagar` pergunta
            # pela URL que a TELA de pagamentos manda, trocando só filtros e
            # paginação. É a segunda chave da ordem das linhas: o dono confere
            # o HTML e a planilha com o sistema aberto ao lado.
            "ordem": ordem,
            # O vencimento do lançamento (`data_do_item`: o `plannedDate`, o
            # mesmo que filtra o período), ISO ou "" — para a coluna VENC. do
            # HTML dos pagamentos (dono, 23/10/2026). A planilha não o lê.
            "vencimento": venc_item.isoformat() if venc_item else "",
            # Não vão para a planilha: são para a remessa (`remessa_dia.py`).
            # O `id` é a única volta do arquivo de retorno até o lançamento,
            # e `parcial` decide se o título ainda pode ir como boleto — o
            # código de barras é do valor cheio, e boleto não se paga pela
            # metade.
            "id": str(item.get("id") or ""),
            "parcial": bool(parcial),
            # Os dois de baixo existem porque a remessa PRECISA da classificação
            # e não pode redescobri-la: reconstruí-la a partir do `status` seria
            # uma segunda regra, e duas regras sobre a mesma linha divergem.
            # `reembolso` é o aviso "PAGAR PARA <pessoa>": o dinheiro vai para
            # alguém que NÃO é o favorecido do lançamento, e o segmento B só
            # tem um par nome/documento — ver MOTIVO_REEMBOLSO.
            # `valor_diverge` é o boleto que contradiz o lançamento; na planilha
            # ele é só um alarme, mas na remessa é o valor que sairia errado.
            # O sócio do "REEMBOLSO X" no documento (dono, 22/10/2026) também:
            # o Pix é dele, e o segmento B tem de declará-lo, não a loja.
            "reembolso": cls == "PAGAR_PARA" or socio is not None,
            "valor_diverge": bool(valor_diverge),
            # Quem recebe o reembolso, resolvido pelo `reembolso.identificar`.
            # Vêm preenchidos JUNTOS e da mesma fonte: é essa amarra que
            # impede o par nome/documento do segmento B de se contradizer —
            # o defeito que barrava todo reembolso.
            "reembolso_nome": pessoa.nome if pessoa else "",
            "reembolso_documento": pessoa.documento if pessoa else "",
            "reembolso_origem": pessoa.origem if pessoa else "",
            "reembolso_impedimento": pessoa.impedimento if pessoa else "",
            # Para quem o dinheiro deste reembolso vai, pelo NOME como está
            # escrito — no aviso "PAGAR PARA" (resolvido ou não) ou depois de
            # "REEMBOLSO" no campo do documento. É o que a pergunta do HTML
            # ("incluir os reembolsos de …?", `html_pagamentos.
            # tirar_reembolsos`) compara; vazio quando a linha não é reembolso.
            "reembolso_para": (
                ((pessoa.nome if pessoa and pessoa.nome else "")
                 or nome_do_reembolso(files)) if cls == "PAGAR_PARA"
                else (quem_o_documento_diz_reembolsar(item, overview)
                      if documento_declara_reembolso(item, overview)
                      else (quem_a_observacao_manda_pagar(coment) or nome_ordem))),
            # Só a linha liberada na tela do dia leva a chave: as da Remessa
            # saem com o MESMO dicionário de sempre.
            **({"bloqueio_liberado": liberado_de} if liberado_de else {}),
        })

    for regs in registros.values():
        # Boleto antes de Pix (a mesma comparação por `tipo` de sempre) e,
        # dentro do tipo, o que aparece por ÚLTIMO no sistema vem primeiro —
        # pedido do dono em 14/09/2026. Até ali a segunda chave era o
        # favorecido em ordem alfabética, e a lista não conversava com a
        # tela que ele tem aberta ao lado para conferir.
        regs.sort(key=lambda r: (r["tipo"], -r["ordem"]))
    omitidos.sort(key=lambda o: (o["conta"], o["motivo"], o["favorecido"]))
    return Resultado(dict(sorted(registros.items())), omitidos)


# --------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------
HEADERS = ["Tipo de Pgto", "Dados do Pgto", "Valor", "Descrição", "Favorecido",
           "Status", "Conferência", "Obs"]
LARGURAS = [13, 40, 14, 52, 28, 24, 40, 42]
COL_VALOR = HEADERS.index("Valor") + 1

ABA_OMITIDOS = "NÃO ENTRARAM"
HEADERS_OMITIDOS = ["Conta", "Tipo de Pgto", "Valor", "Descrição", "Favorecido",
                    "Motivo de não ter entrado"]
LARGURAS_OMITIDOS = [34, 13, 14, 52, 28, 52]


def nomes_de_aba(contas) -> dict:
    """Nome de aba único: o Excel corta em 31 caracteres e não aceita repetido.
    'MORAIS ... - INTER' e '- SICOOB' cortam iguais e derrubavam a gravação."""
    usados, mapa = {ABA_OMITIDOS.casefold()}, {}
    for conta in contas:
        base = re.sub(r"[:\\/?*\[\]]", "-", conta or "SEM CONTA")[:31] or "SEM CONTA"
        nome, n = base, 2
        while nome.casefold() in usados:
            sufixo = f" ({n})"
            nome = base[:31 - len(sufixo)] + sufixo
            n += 1
        usados.add(nome.casefold())
        mapa[conta] = nome
    return mapa


def _formatar(ws, larguras, borda, primeira_linha=3):
    for i, w in enumerate(larguras, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for linha in ws.iter_rows(min_row=primeira_linha):
        for cel in linha:
            cel.border = borda
            cel.alignment = Alignment(vertical="center", wrap_text=True)


def _aba_omitidos(wb, omitidos, cab, borda):
    """As linhas que as regras tiraram, com o motivo de cada uma.

    Existe para a regra poder ser conferida — e corrigida — por quem usa, em
    vez de o pagamento simplesmente não aparecer. Não soma no TOTAL de conta
    nenhuma: nada aqui é para pagar hoje.
    """
    ws = wb.create_sheet(ABA_OMITIDOS)
    ws.append([f"{len(omitidos)} lançamento(s) que as regras deixaram de fora "
               "— confira se alguma linha deveria estar sendo paga"])
    ws["A1"].font = Font(bold=True, size=12)
    ws.append([])
    ws.append(HEADERS_OMITIDOS)
    for c in range(1, len(HEADERS_OMITIDOS) + 1):
        cel = ws.cell(row=3, column=c)
        cel.fill, cel.font = cab[0], cab[1]
        cel.alignment = Alignment(horizontal="center")
    for o in omitidos:
        ws.append([o["conta"], o["tipo"], o["valor"], o["descricao"],
                   o["favorecido"], o["motivo"]])
    _formatar(ws, LARGURAS_OMITIDOS, borda)
    for linha in ws.iter_rows(min_row=4, min_col=3, max_col=3):
        for cel in linha:
            if isinstance(cel.value, (int, float)):
                cel.number_format = 'R$ #,##0.00'
    ws.freeze_panes = "A4"


def gerar_excel(resultado, caminho: Path, log=print) -> Path:
    registros = getattr(resultado, "contas", resultado)
    omitidos = list(getattr(resultado, "omitidos", ()) or ())
    wb = Workbook()
    wb.remove(wb.active)
    fundo_cab = PatternFill("solid", fgColor="1F4E78")
    fonte_cab = Font(color="FFFFFF", bold=True)
    fundo_atencao = PatternFill("solid", fgColor="FCE4D6")
    fino = Side(style="thin", color="D9D9D9")
    borda = Border(left=fino, right=fino, top=fino, bottom=fino)
    abas = nomes_de_aba(registros.keys())

    for conta, regs in registros.items():
        ws = wb.create_sheet(abas[conta])
        ws.append([f"Conta: {conta}"])
        ws["A1"].font = Font(bold=True, size=12)
        ws.append([])
        ws.append(HEADERS)
        for c in range(1, len(HEADERS) + 1):
            cel = ws.cell(row=3, column=c)
            cel.fill, cel.font = fundo_cab, fonte_cab
            cel.alignment = Alignment(horizontal="center")

        for r in regs:
            ws.append([r["tipo"], r["dados"], r["valor"], r["descricao"],
                       r["favorecido"], r["status"], r["conferencia"], r["obs"]])
            if r["status"].startswith("ATEN"):
                for c in range(1, len(HEADERS) + 1):
                    ws.cell(row=ws.max_row, column=c).fill = fundo_atencao

        ws.append([])
        total = ["TOTAL"] + [""] * (len(HEADERS) - 1)
        total[COL_VALOR - 1] = sum(r["valor"] for r in regs)
        ws.append(total)
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
        ws.cell(row=ws.max_row, column=COL_VALOR).font = Font(bold=True)

        _formatar(ws, LARGURAS, borda)
        for linha in ws.iter_rows(min_row=4, min_col=COL_VALOR, max_col=COL_VALOR):
            for cel in linha:
                if isinstance(cel.value, (int, float)):
                    cel.number_format = 'R$ #,##0.00'
        ws.freeze_panes = "A4"

    if omitidos:
        _aba_omitidos(wb, omitidos, (fundo_cab, fonte_cab), borda)

    return _salvar(wb, caminho, log)


def _salvar(wb, caminho: Path, log=print) -> Path:
    """Grava o .xlsx; se estiver aberto no Excel, grava ao lado em vez de
    morrer. Perder uma coleta inteira por causa de um arquivo aberto na tela
    já aconteceu — não pode acontecer de novo."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    try:
        wb.save(caminho)
        return caminho
    except PermissionError:
        pass
    for n in range(2, 20):
        alternativo = caminho.with_name(f"{caminho.stem} ({n}){caminho.suffix}")
        try:
            wb.save(alternativo)
            log(f"  ({caminho.name} está aberto no Excel — salvei como {alternativo.name})")
            return alternativo
        except PermissionError:
            continue
    raise RuntimeError(f"Não consegui gravar {caminho.name}. Feche o Excel e tente de novo.")
