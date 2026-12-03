# -*- coding: utf-8 -*-
"""A chave Pix e os dados bancários das contas PRÓPRIAS e dos sócios, para o
aporte, a transferência e a distribuição saírem no HTML como linha de
pagamento (dono, 03/12/2026: "pode gerar a linha como se fosse um pgto, só
para copiar e colar chave, valor e descrição").

O cadastro é o `pix_contas.json` ao lado do exe, FORA do repositório (CNPJ,
conta e chave): `{"contas": [{"nomes": [...], "curto", "titulo", "titular",
"documento", "banco", "agencia", "conta", "chave", "tipo"}]}`. `nomes` são os
rótulos do painel, da aba Regras e da aba Aportes que querem dizer aquela
conta. Só `nomes` é obrigatório; `tipo` ("CPF", "CELULAR"…) só serve para a
chave de onze dígitos que o formato não decide sozinho.

O casamento é EXATO (`util.norm_espaco`): há contas e sócios de nome parecido,
e chutar aqui é mandar dinheiro para outra pessoa. Nome repetido em dois
registros = sem cadastro, com aviso. Puro: sem Tk, sem rede."""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import util

ARQ = "pix_contas.json"

AVISO_SEM_CADASTRO = f"sem chave nem dados no {ARQ}: pegue no banco"
AVISO_REPETIDO = f"nome repetido no {ARQ}: pegue no banco"
AVISO_SEM_CHAVE = "Sem chave Pix cadastrada no banco: use agência e conta"
AVISO_CHAVE_RUIM = f"a chave do {ARQ} não confere: use agência e conta"
AVISO_CHAVE_RUIM_SEM_DADOS = f"a chave do {ARQ} não confere: pegue no banco"

_CAMPOS = ("curto", "titulo", "titular", "documento", "banco", "agencia",
           "conta", "chave", "tipo")


def carregar(base: Path | None = None) -> tuple[dict, str]:
    """({nome comparável: registro, ou None quando repetido}, aviso).

    Arquivo ausente ou ilegível não derruba o dia: as linhas saem do mesmo
    jeito, sem chave, e o aviso vai para o Registro."""
    caminho = (base or util.pasta_base()) / ARQ
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}, f"{ARQ} não está ao lado do app: aporte e transferência saem sem chave"
    except (OSError, ValueError) as e:
        return {}, f"não li o {ARQ} ({type(e).__name__}): aporte e transferência saem sem chave"
    lista = dados.get("contas") if isinstance(dados, dict) else None
    if not isinstance(lista, list):
        return {}, f"o {ARQ} não tem a lista \"contas\": aporte e transferência saem sem chave"
    cadastro: dict = {}
    for item in lista:
        if not isinstance(item, dict) or not isinstance(item.get("nomes"), list):
            continue
        reg = {c: str(item.get(c) or "").strip() for c in _CAMPOS}
        for nome in {util.norm_espaco(str(n or "")) for n in item["nomes"]} - {""}:
            cadastro[nome] = None if nome in cadastro else reg
    return cadastro, ""


def achar(cadastro, nome) -> tuple[dict, str]:
    """(registro, aviso): registro vazio quando não há, ou quando é ambíguo."""
    alvo = util.norm_espaco(str(nome or ""))
    if alvo not in (cadastro or {}):
        return {}, AVISO_SEM_CADASTRO
    reg = cadastro[alvo]
    return (reg, "") if reg else ({}, AVISO_REPETIDO)


def chave_boa(reg) -> str:
    """A chave como o banco a guarda, ou "" quando falta ou não confere (letra
    O no lugar do zero, caractere de outro alfabeto, dígito verificador)."""
    from . import html_pf  # html_pf importa o html_pagamentos: import tardio
    chave = (reg or {}).get("chave") or ""
    if not chave or not chave.isascii():
        return ""
    original = f"PIX {reg['tipo']}: {chave}" if reg.get("tipo") else ""
    limpa, tipo = html_pf.chave_normalizada(chave, original)
    if tipo == "aleatória" and limpa != chave.lower():
        return ""                        # sobra em volta da chave
    return limpa


def dados_bancarios(reg) -> str:
    """Numa linha só, para copiar; "" sem agência e conta."""
    if not (reg and reg.get("agencia") and reg.get("conta")):
        return ""
    partes = [f"Agência {reg['agencia']}", f"Conta {reg['conta']}", reg.get("banco"),
              _documento(reg), reg.get("titular")]
    return " · ".join(p for p in partes if p)


def _documento(reg) -> str:
    doc = reg.get("documento") or ""
    if not doc:
        return ""
    return f"{'CPF' if len(re.sub(r'[^0-9A-Za-z]', '', doc)) == 11 else 'CNPJ'}: {doc}"


def descricao(acao: str, de, para, cadastro, limite: int) -> str:
    """"APORTE ALFA PARA GAMA LT 10 E 11", como o banco aceita: corta em
    palavra inteira, nunca parte a faixa de lotes (o Anexar leria outro lote)
    e nunca termina no "PARA" sem destino. Usa as peças da descrição das
    linhas comuns."""
    from . import html_pagamentos as hp

    def curto(nome):
        texto = util.norm_espaco(achar(cadastro, nome)[0].get("curto") or str(nome or ""))
        return hp._sem_hifen(hp._palavras(texto, tirar_reembolso=False))

    palavras = hp._que_cabem([acao, *curto(de), "PARA", *curto(para)], limite)
    if palavras and palavras[-1] == "PARA":
        palavras.pop()
    return " ".join(palavras)


def dados_da_linha(acao: str, de, para, centavos: int, cadastro, limite: int) -> dict:
    """O que a linha precisa para pagar: chave OU dados bancários, o titular,
    a descrição e o QR com valor e descrição dentro. Falta vira `aviso_pix`."""
    from . import html_pf
    reg, aviso = achar(cadastro, para)
    texto = descricao(acao, de, para, cadastro, limite)
    chave = chave_boa(reg)
    saida = {"descricao": texto, "favorecido": reg.get("titular") or str(para or ""),
             "chave": "", "dados_banco": "", "aviso_pix": aviso, "pix_montado": "", "qr_svg": ""}
    if not chave:
        banco = saida["dados_banco"] = dados_bancarios(reg)
        if reg.get("chave"):
            saida["aviso_pix"] = AVISO_CHAVE_RUIM if banco else AVISO_CHAVE_RUIM_SEM_DADOS
        elif reg:
            saida["aviso_pix"] = AVISO_SEM_CHAVE if banco else AVISO_SEM_CADASTRO
        return saida
    # Celular: o campo do banco quer DDD e número, sem o 55.
    saida["chave"] = chave[3:] if chave.startswith("+55") else chave
    br = html_pf.pix_estatico(chave, centavos / 100, saida["favorecido"],
                              descricao(acao, de, para, cadastro,
                                        html_pf.limite_da_descricao(chave)))
    if html_pf.qr_pix.valido(br):
        saida["pix_montado"] = br
        try:
            saida["qr_svg"] = html_pf._svg(br, "qr")
        except Exception:  # sem zxing-cpp: fica o copia-e-cola, sem o desenho
            pass
    return saida


def pedido(mov: dict, cadastro) -> dict:
    """O aporte que vem de FORA (diretor, sócio, investidor): a mensagem pronta
    para pedir o dinheiro, no formato que o dono aprovou em 03/12/2026. Sem
    cadastro, `mensagem` vazia e o aviso — nunca mensagem sem para onde mandar."""
    from . import html_pagamentos
    reg, aviso = achar(cadastro, mov["para"])
    titulo = reg.get("titulo") or str(mov["para"] or "")
    saida = {"titulo": titulo, "de": mov["de"], "valor": mov["valor"],
             "centavos": mov["centavos"], "mensagem": "", "aviso": aviso}
    if not reg:
        return saida
    tem_chave, banco = bool(chave_boa(reg)), bool(dados_bancarios(reg))
    if reg["chave"] and not tem_chave:
        saida["aviso"] = AVISO_CHAVE_RUIM if banco else AVISO_CHAVE_RUIM_SEM_DADOS
    if not (tem_chave or banco):
        saida["aviso"] = saida["aviso"] or AVISO_SEM_CADASTRO
        return saida
    valor = html_pagamentos.reais(Decimal(mov["centavos"]) / 100)
    topo = [f"*{titulo}*", f"*Valor do aporte: {valor}*"]
    if tem_chave:
        topo.append(f"Chave Pix: {reg['chave']}")
    baixo = [reg["titular"], _documento(reg)]
    if banco:
        sicoob = "SICOOB" in util.norm_espaco(reg["banco"])
        baixo += [f"Banco: {reg['banco']}" if reg["banco"] else "",
                  f"Agência{'/Cooperativa' if sicoob else ''}: {reg['agencia']}",
                  f"Conta corrente: {reg['conta']}"]
    saida["mensagem"] = "\n\n".join(
        t for t in ("\n".join(topo), "\n".join(b for b in baixo if b)) if t)
    return saida
