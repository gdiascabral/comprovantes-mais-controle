# -*- coding: utf-8 -*-
"""Aba "Pagamentos do dia": a tela fina por cima de `tela_do_dia/`.

Tudo o que decide número mora nos módulos puros ao lado e tem teste sem
janela (`decisoes.py` reúne o que antes seria `if` desta tela). Aqui só se lê
o ERP na thread do navegador (`anx.submeter`, `dona=self`), mostra, pergunta e
grava o dia de trabalho. Nada escreve no Mais Controle: o único caminho até o
ERP é a aba Aportes, depois que a pessoa confere e confirma lá. As abas
antigas continuam no menu até esta estar provada.
"""
from __future__ import annotations

import datetime
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from dataclasses import replace
from threading import Event
from tkinter import messagebox, ttk

import util
import widgets
from conciliacao.aportadores import ler_regras
from conciliacao.config import load_config
from conciliacao.errors import ErpError
from conciliacao.frame import RAIZ_SAIDA
from conciliacao.mapping import AccountMapping
from conciliacao.workbook import WorkbookError, output_name
from nuvem import registro, sessao
from nuvem.pagamentos_do_dia import DiaNaNuvem
from pagamentos_dia import html_pagamentos, ia_do_dia, leitura_do_dia
from pagamentos_dia import pix_contas, reembolso, relatorio
from pagamentos_dia import regras_pagamento as regras_pag
from pagamentos_dia.pagamentos_frame import _carregar_mapas, _historico

from . import aporte_dos_socios as ads
from . import aportes as ap
from . import conferencia as cf
from . import decisoes as dc
from . import dia_de_trabalho as ddt
from . import erp_do_dia, excel_do_dia, geracao, janelas, lancamento_do_erp
from . import agendados as agd
from . import lista_diretor as ldr
from . import nuvem_do_dia, para_aportes, passo2, passo67, recados
from . import pagamentos as pg
from . import saldos as sd
from . import autenticar as au
from . import nuvem_do_dia as _nd
from .agendamentos_na_tela import ConferenciaNaTela
from .autenticar_na_tela import AutenticarNaTela
from .pf_na_tela import AbaPF
from .sicoob_na_tela import LeitorSicoob
from .saldos_para_o_dia import BancosDoDia, tem_banco_lido
from .valores import brl, de_float, ler_valor_editado

px = widgets.px
REMOVER = "remover"
#: Quantas vezes os saldos do ERP são pedidos antes de a leitura desistir.
#: Duas, e não mais: cada pedido já espera a aba calada voltar e tenta de novo
#: por dentro (`erp.central`, 18/11/2026), e pode levar minutos.
TENTATIVAS_DO_SALDO = 2


class TelaDoDiaFrame(ttk.Frame):
    # Larguras a 100% (o `estilo_tabela` escala). A soma de cada tabela cabe
    # no cartão a 1280x800 com o menu aberto e o Windows a 125%: o Treeview
    # não encolhe coluna para caber, ele CORTA as da direita (era o BANCO, a
    # DIFERENÇA e a SITUAÇÃO sumindo). Só a coluna de texto estica (a #0,
    # "CONTA", nas tabelas em árvore), e é ela que ganha a sobra da tela larga.
    COLS_SALDOS = (("conta", "CONTA", 200, "w"), ("sistema", "SISTEMA (ERP)", 125, "e"),
                   ("banco", "BANCO", 125, "e"), ("dif", "DIFERENÇA", 100, "e"),
                   ("situacao", "SITUAÇÃO", 130, "w"))
    # Passo 2 do desenho aprovado: quantos saem da conta e quanto (o já
    # enviado em remessa soma), quantos estão bloqueados (não somam).
    COLS_PAG = (("vao", "VÃO SAIR", 75, "e"), ("a_pagar", "A PAGAR", 115, "e"),
                ("bloq", "BLOQUEADOS", 130, "e"), ("situacao", "SITUAÇÃO", 150, "w"))
    COLS_APT = (("minimo", "MÍNIMO", 95, "e"), ("sugerido", "SUGERIDO", 95, "e"),
                ("definido", "DEFINIDO", 95, "e"), ("falta", "FALTA RATEAR", 100, "e"),
                ("final", "SALDO FINAL", 95, "e"))
    COLS_MAO = (("origem", "DE", 260, "w"), ("destino", "PARA", 260, "w"),
                ("valor", "VALOR", 120, "e"))
    #: O rótulo embaixo da tabela de saldos, sem linha selecionada.
    DETALHE_VAZIO = ("Selecione uma conta para ver a situação inteira e, do valor "
                     "digitado (✎), o original e o motivo.")
    #: Largura da #0 ("CONTA") das tabelas em árvore, a 100%.
    LARGURA_CONTA = 200
    #: Tabela vazia fica baixa (não empurra os passos de baixo para longe);
    #: cheia, cresce até o teto de cada uma e rola dali em diante.
    LINHAS_VAZIA = 3

    def __init__(self, master, anexar_frame):
        super().__init__(master)
        self.anx = anexar_frame
        self.q = queue.Queue()
        self.worker = None
        self._parar = Event()
        self._erro_drain = None
        self.aba_aportes = None
        self.aba_remessa = None
        #: Ligado pelo app: mostra a aba Conciliação (onde mora a Prova de saldos).
        self.ir_para_conciliacao = lambda: None
        # A aba Controle de aportes (ligada pelo app, `ligar_controle`): a
        # leitura dela roda depois do Buscar e dá o aviso de igualar e os
        # sócios da conta-mãe (`aporte_dos_socios`).
        self.controle = None
        self._apuracoes, self._erro_controle = [], "ainda não lido"
        # Ligados pelo app; devolvem True se a aba foi mostrada (o papel de
        # quem entrou pode não a ter).
        self.abrir_aportes = lambda: False
        self.abrir_remessa = lambda: False
        self.cfg = self.mapping = self.leitura = self.modelo = self.periodo = None
        self.contas_erp, self.regras = [], []
        self.dia = None
        self._dia_bloqueado = ""
        self.saldos, self.fora = [], []
        self.pagamentos = {}
        self.aportes = None
        self._iid_aporte = {}
        self.ultimo_arquivo = None
        # Entrega 2: o passo 2 editável, gravado na nuvem. Sem a nuvem lida
        # (`_nuvem_travada`), nada desta parte grava — falha fechada.
        self.lido = None
        self.conferencia = cf.Conferencia()
        self._nuvem_travada = passo2.SEM_NUVEM
        self._gravando = False
        self._iid_pag = {}               # iid da tabela do passo 2 → passo2.LinhaDaTabela
        self._ao_ler_link = None
        self._geracao = 0                # muda a cada _limpar: gravação velha não pinta tela nova
        # "Agendados a confirmar" e passos 6/7: as regras moram em `passo67`.
        self.marcas_agd = {}             # agendado_id → marcado (pré-marca só da prova)
        self.para_marcar_itens = None    # None = "Montar a lista" ainda não foi clicado
        self.lista = []                  # [lista_diretor.LinhaDaLista]
        # As contas já copiadas uma a uma hoje (rótulos), e de que dia.
        self._copiadas_do_dia, self._copiadas_dia = set(), None
        self._lista_ligada = False
        # Campo de datas (pedido do dono, 22/10/2026): nasce com a sugestão de
        # hoje; `_sugerido` é o que o APP pôs, para o Buscar do dia seguinte
        # não ler ontem calado (`decisoes.periodo_da_busca`).
        self._sugerido = dc.textos_sugeridos(datetime.date.today())
        self.v_ini = tk.StringVar(value=self._sugerido[0])
        self.v_fim = tk.StringVar(value=self._sugerido[1])
        # O dia em que os saldos foram lidos (o Buscar): com o ATÉ antes dele,
        # o saldo é o de agora (`decisoes.pergunta_saldo_de_agora`).
        self._lido_no_dia = None
        # Reembolsos que o dono pôs de volta um a um com a caixa desligada
        # (dono, 10/11/2026), e de que dia de trabalho: só da memória da tela,
        # como a própria caixa; outro dia de trabalho começa vazio.
        self._reembolsos_incluidos, self._incluidos_dia = set(), None
        self._autenticacoes = None       # o último "Autenticar no banco", para a releitura
        self._lendo_marca = False
        # Os pagamentos já lidos de uma busca que caiu nos saldos (04/12/2026):
        # só na memória, sobrevive ao `_limpar` e some quando a busca termina.
        self._guardada = None
        self._andamento = dc.Andamento(leitura_do_dia.ETAPAS)
        self._campos_adiantados = (None, None)    # ((DE, ATÉ), dia) escritos ao adiantar
        self._build()
        self.after(150, self._drain)

    # ---------------------------------------------------------------- layout
    def _build(self):
        PADX = px(widgets.PADX)
        cab = widgets.Cabecalho(
            self, "Pagamentos do dia",
            "Saldos, o que vai sair, os aportes e o Excel do dia — numa tela só. "
            "Nada aqui escreve no Mais Controle.",
            trilha="Diário  ›  Pagamentos do dia")
        cab.pack(fill="x", padx=PADX, pady=px((16, 12)))
        # Duas abas no alto (dono, 12/11/2026): PJ é a tela de sempre; PF
        # gera o HTML das contas PF e Moura Dantas (`pf_na_tela.AbaPF`).
        # O Registro e a barra de andamento (a doca) são das duas.
        abas = ttk.Frame(self, style="Fundo.TFrame")
        abas.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self.b_aba_pj = widgets.Botao(abas, "PJ", papel="passo",
                                      command=lambda: self.mostrar_aba("pj"))
        self.b_aba_pj.pack(side="left")
        self.b_aba_pf = widgets.Botao(abas, "PF e Moura Dantas", papel="neutro",
                                      command=lambda: self.mostrar_aba("pf"))
        self.b_aba_pf.pack(side="left", padx=px((8, 0)))
        self._aba = "pj"
        # O meio rola quando não cabe (ver `widgets.AreaRolavel`).
        corpo = widgets.AreaRolavel(self)
        self._corpo = corpo
        self.b1 = widgets.Botao(cab.acoes, "Buscar pagamentos e saldos", papel="acao",
                                command=self.buscar)
        self.b1.pack(side="left")
        # Dono, 10/11/2026: mexeu no ERP (alterou, acrescentou) e quer reler
        # só os lançamentos — os saldos e o Controle de aportes ficam.
        self.b_reler = widgets.Botao(cab.acoes, "Reler só os lançamentos", papel="neutro",
                                     state="disabled", command=self.reler_lancamentos)
        self.b_reler.pack(side="left", padx=px((8, 0)))

        self._padx = PADX
        # SEMPRE no topo (dono, 29/10/2026: o dia começa conferindo no banco o
        # que foi pago antes), com o "Autenticar no banco".
        self.c0 = widgets.Cartao(corpo, "Agendados a confirmar")
        self._ajuda(self.c0, "Agendados esperando a sua resposta, de hoje e de dias anteriores. "
                             "O app marca (☑) só o que ele prova pago — baixa no ERP ou "
                             "retorno do banco; título que sumiu ou mudou de valor espera "
                             "você. Clique na 1ª coluna (ou Espaço) para marcar ou desmarcar.")
        self.lbl_agd_resumo = self._ajuda(self.c0, "")
        self.t_agd = self._tabela(self.c0, passo67.COLS_AGD, arvore=False, altura=8)
        self.t_agd.configure(selectmode="browse")
        self.t_agd.bind("<ButtonRelease-1>", self._clique_agd)
        self.t_agd.bind("<space>", lambda _e: self._alternar_agd(self.t_agd.focus()) or "break")
        linha_agd = ttk.Frame(self.c0)
        linha_agd.pack(fill="x", pady=px((8, 0)))
        self.b_agd_pago = widgets.Botao(linha_agd, "Pago (os marcados)", papel="passo",
                                        state="disabled", command=lambda: self._responder("pago"))
        self.b_agd_nao = widgets.Botao(linha_agd, "Não saiu…", papel="neutro", state="disabled",
                                       command=lambda: self._responder("nao_saiu"))
        self.b_agd_reag = widgets.Botao(linha_agd, "Reagendado…", papel="neutro",
                                        state="disabled",
                                        command=lambda: self._responder("reagendado"))
        self.b_agd_provados = widgets.Botao(linha_agd, "Marcar os provados", papel="neutro",
                                            state="disabled", command=self._marcar_provados)
        for i, b in enumerate((self.b_agd_pago, self.b_agd_nao, self.b_agd_reag,
                               self.b_agd_provados)):
            b.pack(side="left", padx=px((0 if i == 0 else 8, 0)))
        self.autenticar = AutenticarNaTela(linha_agd, tela=self)
        self.autenticar.b.pack(side="right")
        self.lbl_agd_vazio = self._ajuda(self.c0, "Clique em Buscar: os agendados que "
                                                  "esperam resposta aparecem aqui, e o "
                                                  "«Autenticar no banco» confere no Sicoob "
                                                  "o que já foi pago.")
        self.c0.pack(fill="x", padx=PADX, pady=px((0, 12)))

        c1 = self.c1 = widgets.Cartao(corpo, "Saldos", 1)
        c1.pack(fill="x", padx=PADX, pady=px((0, 12)))
        # O período do Buscar, no topo do cartão 1, como na Remessa/Retorno.
        # O dia de trabalho é o ATÉ; o Sicoob só é lido quando ele é hoje.
        datas = ttk.Frame(c1)
        datas.pack(fill="x", pady=px((0, 8)))
        widgets.Campo(datas, "De", lambda p: widgets.CampoData(p, self.v_ini)
                      ).pack(side="left", padx=px((0, 16)))
        widgets.Campo(datas, "Até", lambda p: widgets.CampoData(p, self.v_fim)
                      ).pack(side="left", padx=px((0, 16)))
        widgets.Botao(datas, "Hoje", papel="neutro", command=self._datas_de_hoje
                      ).pack(side="left", pady=px((15, 0)))
        # Dono, 19/11/2026: ele deixa pagamentos para trás de propósito e
        # recuava o DE à mão todo dia. O recuo é o da última busca dele.
        widgets.Botao(datas, "Em aberto até hoje", papel="neutro",
                      command=self._datas_em_aberto
                      ).pack(side="left", padx=px((8, 0)), pady=px((15, 0)))
        self._ajuda(c1, "As que não batem sobem para o topo. Clique no valor do sistema ou "
                        "do banco para editar (Enter edita o do banco): o valor digitado leva "
                        "✎, o original e o motivo (opcional) aparecem embaixo da tabela, "
                        "na linha selecionada, e o ajuste vale só para o dia. Nas "
                        "contas do Sicoob o banco vem lido (Reler Sicoob refaz); nas do "
                        "Inter, o que a Prova de saldos leu nas últimas 2 horas; o "
                        "digitado vale por cima do lido.")
        # Entrega 4: a hora da leitura do Sicoob e o "Reler Sicoob" no alto do
        # passo 1 (spec). Tudo do Sicoob mora em `sicoob_na_tela`.
        self.sicoob = LeitorSicoob(c1, tela=self)
        # O Inter e a Caixa dos arquivos do dia (Prova de saldos ou Autenticar
        # no banco) entram na coluna do banco (dono, 16/11 e 30/11/2026).
        self.inter_do_dia = BancosDoDia(log=self._log)
        self.sicoob.barra.pack(fill="x", pady=px((6, 0)))
        # Prova de saldos: desde 29/10/2026 mora na aba Conciliação (spec da
        # aba); aqui fica só o caminho até ela, ligado pelo app.
        self.b_prova = widgets.Botao(c1, "Prova de saldos → aba Conciliação", papel="link",
                                     command=lambda: self.ir_para_conciliacao())
        self.b_prova.pack(anchor="w", pady=px((6, 0)))
        self.t_saldos = self._tabela(c1, self.COLS_SALDOS, arvore=False, altura=8)
        self.t_saldos.bind("<ButtonRelease-1>", self._clique_saldo)
        self.t_saldos.bind("<Return>", self._enter_saldo)
        # A frase inteira da situação e o original do digitado: na célula vai
        # o curto (`sd.celula`, `situacao_curta`), que cabe a 1280 px.
        self.lbl_saldo_detalhe = self._ajuda(c1, self.DETALHE_VAZIO, pady=px((6, 0)))
        self.t_saldos.bind("<<TreeviewSelect>>", lambda _e: self._mostrar_detalhe_saldo(),
                           add="+")

        c2 = widgets.Cartao(corpo, "Pagamentos por conta", 2)
        c2.pack(fill="x", padx=PADX, pady=px((0, 12)))
        # O período lido fica à vista (o escolhido no cartão 1 pode ter
        # mudado depois do Buscar), mas só DEPOIS de buscar — vazio, o rótulo era uma linha em branco
        # em cima da ajuda (`mostrar_periodo`).
        self.lbl_periodo = ttk.Label(c2, style="Secao.TLabel", text="")
        # A nuvem que não respondeu: em vermelho, fora do layout quando vazio.
        self.lbl_nuvem = self._ajuda(c2, "", estilo="Erro.TLabel")
        self.lbl_nuvem.pack_forget()
        self._ajuda_pag = self._ajuda(
            c2, "A pagar = o que sai da conta: os aptos de hoje e o que já foi "
                "enviado em remessa e ainda não está pago (esse não é gerado de "
                "novo). Bloqueados (não aptos) não somam. Abra a conta para ver. "
                "Selecione uma linha e use os botões abaixo.")
        self.t_pag = self._tabela(c2, self.COLS_PAG, arvore=True, altura=10)
        self.t_pag.configure(selectmode="browse")    # uma linha por ação
        linha_pag = ttk.Frame(c2)
        linha_pag.pack(fill="x", pady=px((8, 0)))
        self.b_liberar = widgets.Botao(linha_pag, "Incluir mesmo assim…", papel="neutro",
                                       state="disabled", command=self._liberar)
        self.b_desmarcar = widgets.Botao(linha_pag, "Desmarcar", papel="neutro",
                                         state="disabled", command=self._desmarcar)
        self.b_editar = widgets.Botao(linha_pag, "Editar…", papel="neutro",
                                      state="disabled", command=self._editar)
        self.b_desfazer = widgets.Botao(linha_pag, "Desfazer", papel="neutro",
                                        state="disabled", command=self._desfazer)
        # À mão só se remove (decisão do coordenador): nunca "desmarcar".
        self.b_remover = widgets.Botao(linha_pag, "Remover à mão", papel="neutro",
                                       state="disabled", command=self._remover_a_mao)
        self.b_a_mao = widgets.Botao(linha_pag, "+ Pagamento à mão…", papel="neutro",
                                     state="disabled", command=self._novo_a_mao)
        for i, b in enumerate(self._botoes_do_passo2):
            b.pack(side="left", padx=px((0 if i == 0 else 8, 0)))
        # Reembolso dos nomes do `confirmar_antes.json` (dono, 28/10/2026):
        # desligado, as linhas deles saem de tudo, como um "Desmarcar" que
        # não vai à nuvem (`geracao.sem_reembolsos`). Substitui a pergunta
        # que o HTML fazia.
        self._pessoas_reembolso = regras_pag.carregar_confirmar()
        self.var_reembolso = tk.BooleanVar(value=True)
        if self._pessoas_reembolso:
            ttk.Checkbutton(linha_pag, variable=self.var_reembolso,
                            command=self._trocar_reembolso,
                            text="Reembolso para " + " e ".join(
                                self._pessoas_reembolso)).pack(side="right")

        c3 = widgets.Cartao(corpo, "Aportes", 3)
        c3.pack(fill="x", padx=PADX, pady=px((0, 12)))
        # Erro em cima, em vermelho, e atenção à parte: a conta-mãe negativa
        # não pode se perder no meio de "falta ratear".
        # Vazios saem do layout (`_mostrar_alertas`): rótulo vazio empacotado
        # é uma linha em branco embaixo do título do cartão.
        alertas = ttk.Frame(c3)
        alertas.pack(fill="x")
        self.lbl_alerta = self._ajuda(alertas, "", estilo="Erro.TLabel")
        self.lbl_avisos = self._ajuda(alertas, "", estilo="Atencao.TLabel")
        self._mostrar_alertas("", "")
        # Quem precisa aportar para igualar (dono, 29/10/2026), pela apuração
        # do Controle de aportes; vazio sai do layout.
        self.lbl_igualar = self._ajuda(c3, "", estilo="Atencao.TLabel")
        self.lbl_igualar.pack_forget()
        self._ajuda(c3, "Para cada conta que precisa: o mínimo, quem põe e quanto, e o que "
                        "ainda falta ratear. A conta-mãe vem primeiro, com o que entra e o "
                        "que sai para as filhas. A regra sugere; dois cliques (ou Enter) no "
                        "aportador para digitar o valor dele.", pady=px((6, 0)))
        self.t_apt = self._tabela(c3, self.COLS_APT, arvore=True, altura=10)
        self.t_apt.bind("<Double-1>", self._duplo_aporte)
        self.t_apt.bind("<Return>", self._enter_aporte)

        ttk.Label(c3, text="Movimentos à mão", style="Secao.TLabel"
                  ).pack(anchor="w", pady=px((12, 0)))
        self._ajuda(c3, "Dinheiro que entra ou sai de uma conta sem ser aporte da aba "
                        "Regras: o diretor ou sócio que aporta, a transferência entre contas, a "
                        "distribuição de lucros para um sócio. Entram no mínimo e no saldo "
                        "final, na seção «À MÃO» do Excel e no HTML: como pagamento da conta "
                        "que manda ou, vindo de fora, como mensagem pronta para pedir.")
        self.t_mao = self._tabela(c3, self.COLS_MAO, arvore=False, altura=4)
        self.t_mao.bind("<Delete>", lambda _e: self._remover_movimento())
        linha_mao = ttk.Frame(c3)
        linha_mao.pack(fill="x", pady=px((8, 0)))
        self.b_mao_mae = widgets.Botao(linha_mao, "+ Aporte de fora", papel="neutro",
                                       state="disabled",
                                       command=lambda: self._novo_movimento(de_fora=True))
        self.b_mao_transf = widgets.Botao(linha_mao, "+ Transferência entre contas",
                                          papel="neutro", state="disabled",
                                          command=lambda: self._novo_movimento(de_fora=False))
        self.b_mao_dist = widgets.Botao(linha_mao, "+ Distribuição de lucros",
                                        papel="neutro", state="disabled",
                                        command=self._nova_distribuicao)
        self.b_mao_tirar = widgets.Botao(linha_mao, "Remover o selecionado", papel="link",
                                         state="disabled", command=self._remover_movimento)
        for i, b in enumerate((self.b_mao_mae, self.b_mao_transf, self.b_mao_dist,
                               self.b_mao_tirar)):
            b.pack(side="left", padx=px((0 if i == 0 else 8, 0)))

        linha = ttk.Frame(c3)
        linha.pack(fill="x", pady=px((12, 0)))
        self.b_sugestao = widgets.Botao(linha, "Preencher com a sugestão da regra",
                                        papel="neutro", state="disabled",
                                        command=self._usar_sugestoes)
        self.b_sugestao.pack(side="left")
        self.b_mandar = widgets.Botao(linha, "Mandar para a aba Aportes", papel="passo",
                                      state="disabled", command=self._mandar_aportes)
        self.b_mandar.pack(side="left", padx=px((8, 0)))

        c4 = widgets.Cartao(corpo, "Gerar", 4)
        c4.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self._ajuda(c4, "Sai o mesmo de hoje — e o Excel do painel do dia, cópia com os "
                        "números da tela (ajustes e aportes).", pady=px((0, 8)))
        botoes = ttk.Frame(c4)
        botoes.pack(fill="x")
        self.b_excel = widgets.Botao(botoes, "Excel do painel do dia", papel="passo",
                                     state="disabled", command=self._gerar_excel)
        self.b_planilha = widgets.Botao(botoes, "Planilha por conta", papel="neutro",
                                        state="disabled", command=self._gerar_planilha)
        self.b_html = widgets.Botao(botoes, "HTML dos pagamentos", papel="neutro",
                                    state="disabled", command=self._gerar_html)
        self.b_remessa = widgets.Botao(botoes, "Remessa do Sicoob…", papel="neutro",
                                       state="disabled", command=self._ir_para_remessa)
        # Na ordem do desenho aprovado: o de hoje primeiro, a cópia do dia por último.
        for i, b in enumerate((self.b_html, self.b_planilha, self.b_remessa, self.b_excel)):
            b.pack(side="left", padx=px((0 if i == 0 else 8, 0)))

        c5 = widgets.Cartao(corpo, "Agendar (no banco)", 5)
        c5.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self._ajuda(c5, "Agende no banco como sempre — isto fica fora do app. «Conferir "
                        "agendamentos» confronta o que ficou pendente de assinatura no "
                        "Sicoob com o HTML do dia (só leitura: nada é assinado). Depois, "
                        "marque aqui embaixo o que agendou.")
        # Dono, 23/10/2026: o mesmo "Conferir agendamentos" da Remessa/Retorno,
        # contra o HTML do dia desta tela. Tudo dele mora em `agendamentos_na_tela`.
        self.agendamentos = ConferenciaNaTela(c5, tela=self)
        self.agendamentos.b_conferir.pack(anchor="w", pady=px((8, 0)))

        c6 = widgets.Cartao(corpo, "Marcar agendados", 6)
        c6.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self._ajuda(c6, "«Montar a lista» traz o que sai hoje, tudo marcado: desmarque o que "
                        "não agendou e grave. O já marcado hoje aparece apagado e não vai de "
                        "novo. Clique na 1ª coluna (ou Espaço) para marcar ou desmarcar.")
        self.t_marcar = self._tabela(c6, passo67.COLS_MARCAR, arvore=False, altura=10)
        self.t_marcar.configure(selectmode="browse")
        self.t_marcar.bind("<ButtonRelease-1>", self._clique_marcar)
        self.t_marcar.bind("<space>",
                           lambda _e: self._alternar_marcar(self.t_marcar.focus()) or "break")
        linha6 = ttk.Frame(c6)
        linha6.pack(fill="x", pady=px((8, 0)))
        self.b_montar = widgets.Botao(linha6, "Montar a lista", papel="neutro", state="disabled",
                                      command=self._montar_para_marcar)
        self.b_gravar_agd = widgets.Botao(linha6, "Gravar agendados", papel="passo",
                                          state="disabled", command=self._gravar_agendados)
        self.b_montar.pack(side="left")
        self.b_gravar_agd.pack(side="left", padx=px((8, 0)))

        c7 = widgets.Cartao(corpo, "Lista do diretor", 7)
        c7.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self._ajuda(c7, "Só o que foi agendado hoje, uma linha por conta. ↑/↓ mudam a ordem "
                        "(dentro dos numerados ou dentro dos demais); «Ordinal» liga ou "
                        "desliga o 1º, 2º…; o nome curto fica gravado para os próximos dias. "
                        "Nome com «~» é a sugestão do app: já copia assim; «Nome curto…» "
                        "troca e «Gravar sugestões» grava todas.")
        self.t_lista = self._tabela(c7, passo67.COLS_LISTA, arvore=False, altura=10)
        self.t_lista.configure(selectmode="browse")
        self.t_lista.bind("<<TreeviewSelect>>", lambda _e: self._ligar_lista())
        linha7 = ttk.Frame(c7)
        linha7.pack(fill="x", pady=px((8, 0)))
        self.b_subir = widgets.Botao(linha7, "↑", papel="neutro", state="disabled",
                                     command=lambda: self._lista_mover(-1))
        self.b_descer = widgets.Botao(linha7, "↓", papel="neutro", state="disabled",
                                      command=lambda: self._lista_mover(1))
        self.b_ordinal = widgets.Botao(linha7, "Ordinal sim/não", papel="neutro",
                                       state="disabled", command=self._lista_ordinal)
        self.b_nome = widgets.Botao(linha7, "Nome curto…", papel="neutro", state="disabled",
                                    command=self._nome_curto)
        self.b_sugestoes = widgets.Botao(linha7, "Gravar sugestões", papel="neutro",
                                         state="disabled", command=self._gravar_sugestoes)
        self.b_copiar = widgets.Botao(linha7, "Copiar para o WhatsApp", papel="passo",
                                      state="disabled", command=self._copiar_lista)
        # Uma mensagem por conta (dono, 28/10/2026): copia, cola, Enter, e a
        # próxima. A linha copiada ganha ✓ na ORDEM. Numa linha própria, para
        # a fileira de cima não cortar a 1280 px.
        linha7b = ttk.Frame(c7)
        linha7b.pack(fill="x", pady=px((8, 0)))
        self.b_copiar_linha = widgets.Botao(linha7b, "Copiar a linha", papel="neutro",
                                            state="disabled",
                                            command=lambda: self._copiar_uma(proxima=False))
        self.b_copiar_proxima = widgets.Botao(linha7b, "Copiar a próxima", papel="passo",
                                              state="disabled",
                                              command=lambda: self._copiar_uma(proxima=True))
        self.t_lista.bind("<Double-1>", lambda _e: self._copiar_uma(proxima=False), add="+")
        for i, b in enumerate(self._botoes_da_lista):
            b.pack(side="left", padx=px((0 if i == 0 or b is self.b_copiar_linha else 8, 0)))

        acao = ttk.Frame(self, style="Fundo.TFrame")
        acao.pack(fill="x", padx=PADX, pady=px((0, 10)))
        btns = ttk.Frame(acao, style="Fundo.TFrame")
        btns.pack(side="right", padx=px((16, 0)))
        self.b_stop = widgets.Botao(btns, "⏹  Parar", papel="perigo", state="disabled",
                                    command=self._parar_click)
        self.b_stop.pack(side="left")
        self.b_pasta = widgets.Botao(btns, "📂  Abrir a pasta", papel="neutro",
                                     state="disabled",
                                     command=lambda: self._abrir(self.ultimo_arquivo.parent
                                                                 if self.ultimo_arquivo else None))
        self.b_pasta.pack(side="left", padx=px((8, 0)))
        self.barra_exec = widgets.BarraExecucao(acao)
        self.barra_exec.pack(side="left", fill="x", expand=True)
        self.lbl, self.pb = self.barra_exec.lbl, self.barra_exec.pb
        self.reg = widgets.Cartao(self, "Registro", padding=(12, 10))
        self.reg.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self.log = tk.Text(self.reg, wrap="word", relief="flat", borderwidth=0,
                           highlightthickness=0)
        self.log.pack(fill="both", expand=True)
        widgets.estilo_log(self.log)
        widgets.registro_elastico(self.reg, self.log)
        corpo.encaixar(acao, self.reg)
        # A aba PF: área própria, montada já, mostrada só pelo botão.
        self._corpo_pf = widgets.AreaRolavel(self)
        self.pf = AbaPF(self._corpo_pf, self)

    def mostrar_aba(self, qual: str):
        """Troca o meio da tela entre PJ e PF; cabeçalho e doca ficam."""
        if qual == self._aba:
            return
        self._aba = qual
        pj = qual == "pj"
        self.b_aba_pj.papel("passo" if pj else "neutro")
        self.b_aba_pf.papel("neutro" if pj else "passo")
        (self._corpo_pf if pj else self._corpo).pack_forget()
        (self._corpo if pj else self._corpo_pf).pack(side="top", fill="both", expand=True)
        for b in (self.b1, self.b_reler):
            b.pack_forget()
        if pj:
            self.b1.pack(side="left")
            self.b_reler.pack(side="left", padx=px((8, 0)))

    @property
    def _botoes_do_dia(self):
        """Os que só fazem sentido com uma leitura inteira na tela."""
        return (self.b_excel, self.b_planilha, self.b_html, self.b_remessa, self.b_mandar,
                self.b_sugestao, self.b_mao_mae, self.b_mao_transf, self.b_mao_dist,
                self.b_mao_tirar, *self._botoes_do_passo2, *self._botoes_67, *self._botoes_da_lista)

    @property
    def _botoes_do_passo2(self):
        """Os que GRAVAM na nuvem: apagados sem a nuvem lida e durante uma
        gravação (`passo2.botoes`, o campo `passo2`)."""
        return (self.b_liberar, self.b_desmarcar, self.b_editar, self.b_desfazer,
                self.b_remover, self.b_a_mao)

    @property
    def _botoes_67(self):
        """"Agendados a confirmar" e passo 6: a mesma regra do passo 2 (nuvem
        lida, sem gravação em andamento)."""
        return (self.b_agd_pago, self.b_agd_nao, self.b_agd_reag, self.b_agd_provados,
                self.b_montar, self.b_gravar_agd)

    @property
    def _botoes_da_lista(self):
        return (self.b_subir, self.b_descer, self.b_ordinal, self.b_nome, self.b_sugestoes,
                self.b_copiar, self.b_copiar_linha, self.b_copiar_proxima)

    def _ligar_botoes(self):
        """O que fica ligado vem de `passo2.botoes`: gravando na nuvem, nada
        (nem gerar, nem mandar aportes, nem buscar); sem leitura, só buscar;
        sem apuração, sem os geradores; nuvem travada, sem o passo 2."""
        b = passo2.botoes(tem_leitura=self.leitura is not None, gravando=self._gravando,
                          travada=self._nuvem_travada,
                          sem_geradores=(self.leitura is not None
                                         and bool(dc.motivo_sem_geradores(self.leitura))))

        def estado(ligado):
            return "normal" if ligado else "disabled"
        for w in (self.b_excel, self.b_mandar, self.b_sugestao, self.b_mao_mae,
                  self.b_mao_transf, self.b_mao_dist, self.b_mao_tirar):
            w.configure(state=estado(b.dia))
        for w in (self.b_planilha, self.b_html, self.b_remessa):
            w.configure(state=estado(b.geradores))
        lendo = self._lendo
        for w in (*self._botoes_do_passo2, *self._botoes_67):
            w.configure(state=estado(b.passo2 and not lendo))
        self._lista_ligada = b.passo2 and not lendo
        self._ligar_lista()
        # Durante a leitura quem manda no Buscar é a mensagem "botoes" do `_t_ler`.
        if not (self.worker and not self.worker.done()):
            self.b1.configure(state=estado(b.buscar))
            self.b_reler.configure(state=estado(b.buscar and self.leitura is not None))
        # O "Reler Sicoob" segue a regra do Excel (leitura na tela, sem gravação).
        self.sicoob.ligar(b.dia)

    def _ligar_lista(self):
        """↑/↓ só dentro do mesmo lado (numerados × demais), pela seleção."""
        estados = passo67.botoes_da_lista(self.lista, self._indice_lista(),
                                          ligado=self._lista_ligada)
        for chave, w in zip(("subir", "descer", "ordinal", "nome", "sugestoes", "copiar",
                             "linha", "proxima"), self._botoes_da_lista):
            w.configure(state="normal" if estados[chave] else "disabled")

    @staticmethod
    def _ajuda(pai, texto, *, estilo="Tenue.TLabel", pady=0):
        """Texto que quebra a linha na largura do cartão. `wraplength` fixo
        cortava a frase à direita na janela estreita ("o motivo é o..."): a
        largura certa só se sabe depois do layout, e muda com a janela."""
        lbl = ttk.Label(pai, style=estilo, text=texto, justify="left")
        lbl.pack(fill="x", anchor="w", pady=pady)

        def _quebrar(e):
            if e.width > 1 and str(lbl.cget("wraplength")) != str(e.width):
                lbl.configure(wraplength=e.width)
        lbl.bind("<Configure>", _quebrar, add="+")
        return lbl

    def _tabela(self, pai, colunas, *, arvore: bool, altura: int):
        grade = ttk.Frame(pai)
        grade.pack(fill="both", expand=True, pady=px((8, 0)))
        t = ttk.Treeview(grade, columns=[c[0] for c in colunas],
                         show="tree headings" if arvore else "headings",
                         height=self.LINHAS_VAZIA)
        t._altura_maxima = altura
        if arvore:
            t.heading("#0", text="CONTA", anchor="w")
            t.column("#0", width=px(self.LARGURA_CONTA), anchor="w", stretch=True)
        for chave, titulo, largura, ancora in colunas:
            t.heading(chave, text=titulo, anchor=ancora)
            # Sem `px`: o `estilo_tabela` escala as colunas de dados (e só
            # elas, guardando a largura de origem); a #0 é escalada acima.
            # Valor não estica (fica colado no título); texto ganha a sobra.
            t.column(chave, width=largura, anchor=ancora, stretch=ancora == "w")
        widgets.estilo_tabela(t, ordenavel=False)
        # A barra ANTES da tabela: empacotada depois, ela só ganhava o que a
        # tabela deixasse — nada, quando as colunas passavam da largura.
        ttk.Scrollbar(grade, orient="vertical", command=t.yview).pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        if arvore:
            for ev in ("<<TreeviewOpen>>", "<<TreeviewClose>>"):
                t.bind(ev, lambda _e, t=t: t.after_idle(self._ajustar_altura, t), add="+")
        return t

    def _ajustar_altura(self, t):
        """Linhas à vista (filhos só de conta aberta), entre o mínimo da
        tabela vazia e o teto dela."""
        def visiveis(pai):
            n = 0
            for iid in t.get_children(pai):
                n += 1
                if t.item(iid, "open"):
                    n += visiveis(iid)
            return n
        try:
            t.configure(height=max(self.LINHAS_VAZIA,
                                   min(visiveis(""), t._altura_maxima)))
        except tk.TclError:
            pass                         # aba fechada antes do idle

    # ------------------------------------------------------------- mensagens
    def _log(self, msg=""):
        self.q.put(("log", msg))

    def _drain(self):
        try:
            while True:
                tipo, valor = self.q.get_nowait()
                if tipo == "log":
                    self.log.insert("end", f"{valor}\n")
                    self.log.see("end")
                elif tipo == "status":
                    self.lbl.configure(text=valor)
                    self._andamento.texto_livre(valor)
                elif tipo == "etapa":
                    self._andamento.etapa(valor)
                elif tipo == "feito":
                    self._andamento.feito(*valor)
                elif tipo == "ocupado":
                    self._andamento.ligar(valor)
                    (self.pb.start(12) if valor else self.pb.stop())
                elif tipo == "botoes":
                    self.b1.configure(state=valor)
                    self.b_stop.configure(state="disabled" if valor == "normal" else "normal")
                    self._lendo_marca = valor != "normal"
                    if valor == "normal":
                        # A releitura que falhou deixa a leitura de antes na
                        # tela: os botões dela voltam como estavam.
                        self._ligar_botoes()
                        self.b_reler.configure(state="normal" if (
                            self.leitura is not None and not self._gravando) else "disabled")
                    else:
                        self.b_reler.configure(state="disabled")
                elif tipo == "leitura":
                    self._receber_leitura(valor)
                elif tipo == "gravou":
                    self._receber_gravacao(*valor)
                elif tipo == "link_lido":
                    if self._ao_ler_link is not None:
                        self._ao_ler_link(*valor)
                elif tipo == "aviso":
                    messagebox.showwarning(*valor)
        except queue.Empty:
            pass
        except Exception as e:                              # noqa: BLE001
            # A bomba de UI nunca morre (ver o `_drain` da Conciliação).
            motivo = repr(e)
            if motivo != self._erro_drain:
                self._erro_drain = motivo
                self.q.put(("log", f"[!] falha ao atualizar a tela: {motivo}"))
        finally:
            texto = self._andamento.texto()
            if texto and self.lbl.cget("text") != texto:
                self.lbl.configure(text=texto)
            self.after(150, self._drain)

    def aplicar_cores(self, escuro: bool):
        try:
            widgets.estilo_log(self.log, escuro)
            # As cores das linhas (zebra, atenção, erro) são tags gravadas na
            # tabela quando ela nasce: sem repassar, trocar o tema deixava as
            # linhas claras dentro do app escuro. As larguras não mudam (o
            # `estilo_tabela` guarda as de origem).
            for t in (self.t_saldos, self.t_pag, self.t_apt, self.t_mao, self.t_agd,
                      self.t_marcar, self.t_lista):
                widgets.estilo_tabela(t, ordenavel=False)
        except tk.TclError:
            pass

    def fechar(self):
        """O `_sair` do app chama `fechar` de toda aba: a leitura do Sicoob
        para entre uma conta e outra (a thread é daemon)."""
        self.sicoob.fechar()
        self.agendamentos.fechar()
        self.autenticar.fechar()

    def sicoob_ocupado(self) -> str | None:
        """Esta aba está com o Chrome do Sicoob? (o saldo OU a conferência dos
        agendamentos). É o que as outras abas que abrem o mesmo perfil
        perguntam, ligado no `comprovantes_app.py`."""
        return (self.sicoob.ocupado() or self.agendamentos.ocupado()
                or self.autenticar.ocupado())

    def _parar_click(self):
        self._parar.set()
        self.lbl.configure(text="Parando...")
        self.b_stop.configure(state="disabled")

    @staticmethod
    def _abrir(alvo):
        if alvo and alvo.exists():
            try:
                os.startfile(alvo)                          # noqa: S606 (Windows)
            except Exception:                               # noqa: BLE001
                subprocess.Popen(["explorer", str(alvo)])

    # ---------------------------------------------------------------- leitura
    def buscar(self):
        if self.worker and not self.worker.done():
            return
        if self._gravando:
            messagebox.showinfo("Pagamentos do dia", "Espere a gravação na nuvem terminar.")
            return
        # Recusar ANTES de apagar os botões (ver "Um navegador, seis abas").
        if self.anx.avisar_se_ocupado("os Pagamentos do dia", aba=self):
            return
        hoje = datetime.date.today()
        if dc.campos_de_outro_dia((self.v_ini.get().strip(), self.v_fim.get().strip()),
                                  *self._campos_adiantados, hoje):
            self._log("O período com boletos adiantados era de outro dia: voltei para o de hoje.")
            self._datas_de_hoje()
        try:
            # ATÉ depois de hoje adianta os boletos dos dias seguintes (dono,
            # 29/10/2026); o período do dia continua terminando hoje.
            periodo, adiantar_ate = dc.busca_do_dia(self.v_ini.get(), self.v_fim.get(),
                                                    self._sugerido, hoje)
        except ValueError as e:
            messagebox.showinfo("Pagamentos do dia", str(e))
            return
        guardada = self._perguntar_se_continua(periodo, adiantar_ate)
        self._mostrar_datas(periodo, hoje, adiantar_ate)
        dias = dc.dias_a_lembrar(periodo, hoje)
        if dias:
            dc.gravar_dias_em_aberto(util.pasta_base(), dias)
        self._limpar()
        self._parar.clear()
        self._lendo_marca = True
        if adiantar_ate:
            self._log(dc.frase_dos_adiantados(periodo, adiantar_ate))
        self.q.put(("botoes", "disabled"))
        self.q.put(("ocupado", True))
        self.q.put(("status", f"Lendo {periodo.descrever()}..."))
        self.worker = self.anx.submeter("Pagamentos do dia — ler", self._t_ler,
                                        periodo, False, guardada, adiantar_ate, dona=self)

    def _perguntar_se_continua(self, periodo, adiantar_ate=None):
        """A leitura guardada, se serve e a pessoa quer continuar dela; senão
        None (lê tudo) e a guardada é jogada fora."""
        guardada = dc.guardada_que_serve(self._guardada, periodo, datetime.datetime.now(),
                                         adiantar_ate)
        if guardada is not None:
            if not messagebox.askyesno("Continuar de onde parou?",
                                       dc.pergunta_continuar(guardada), default="no"):
                guardada = None
            elif dc.guardada_que_serve(guardada, periodo, datetime.datetime.now(),
                                       adiantar_ate) is None:
                # A pergunta ficou aberta além da validade.
                self._log("Os pagamentos guardados venceram: lendo tudo de novo.")
                guardada = None
        self._guardada = guardada
        return guardada

    def reler_lancamentos(self):
        """Lê de novo SÓ os lançamentos (e a nuvem do dia, que decide sobre
        eles) do mesmo período da tela; os saldos lidos, o Sicoob e o
        Controle de aportes ficam (dono, 10/11/2026: "faço algumas
        alterações / acrescento coisas no ERP e quero reler"). A tela de
        antes fica à vista até a nova chegar, com os botões apagados; se a
        releitura falhar, ela continua valendo."""
        if self.worker and not self.worker.done():
            return
        if self.leitura is None or self.periodo is None:
            return
        if self._gravando:
            messagebox.showinfo("Pagamentos do dia", "Espere a gravação na nuvem terminar.")
            return
        if self.anx.avisar_se_ocupado("os Pagamentos do dia", aba=self):
            return
        periodo, adiantar_ate = self.periodo, getattr(self.leitura, "adiantar_ate", None)
        guardada = self._perguntar_se_continua(periodo, adiantar_ate)
        self._parar.clear()
        self._lista_ligada = False
        self._ligar_lista()
        for b in self._botoes_do_dia:
            b.configure(state="disabled")
        self.sicoob.ligar(False)
        self._lendo_marca = True
        self.q.put(("botoes", "disabled"))
        self.q.put(("ocupado", True))
        self.q.put(("status", f"Relendo os lançamentos de {periodo.descrever()}..."))
        self._log(f"\nRelendo os lançamentos e o saldo do sistema ({periodo.descrever()}); "
                  "o Sicoob e o Controle de aportes continuam os da última busca.")
        self.worker = self.anx.submeter("Pagamentos do dia — reler lançamentos", self._t_ler,
                                        periodo, True, guardada, adiantar_ate, dona=self)

    def _mostrar_datas(self, periodo, hoje, adiantar_ate=None):
        """Os campos mostram o período que vai ser lido (o invertido sai
        desvirado; a sugestão de ontem, a de hoje; com adiantados, o ATÉ
        escolhido continua lá)."""
        ini, fim = f"{periodo.inicio:%d/%m/%Y}", f"{(adiantar_ate or periodo.fim):%d/%m/%Y}"
        # Com adiantados, os campos ficam com o ATÉ no futuro: anotados com o
        # dia, para o Buscar de amanhã não os usar (`dc.campos_de_outro_dia`).
        self._campos_adiantados = ((ini, fim), hoje) if adiantar_ate else (None, None)
        self.v_ini.set(ini)
        self.v_fim.set(fim)
        if (ini, fim) == dc.textos_sugeridos(hoje):
            self._sugerido = (ini, fim)

    def _datas_de_hoje(self):
        self._campos_adiantados = (None, None)
        self._sugerido = dc.textos_sugeridos(datetime.date.today())
        self.v_ini.set(self._sugerido[0])
        self.v_fim.set(self._sugerido[1])

    def _datas_em_aberto(self):
        """De N dias atrás até hoje; N é o recuo da última busca (ou 7)."""
        ini, fim = dc.textos_em_aberto(datetime.date.today(),
                                       dc.ler_dias_em_aberto(util.pasta_base()))
        self.v_ini.set(ini)
        self.v_fim.set(fim)

    def _saldo_falhou(self, tentativa, erro):
        """Na thread do navegador: a leitura dos pagamentos FICA, e só os
        saldos são pedidos de novo (`dc.tentar_de_novo`)."""
        motivo = (str(erro).splitlines() or [type(erro).__name__])[0]
        if tentativa < TENTATIVAS_DO_SALDO:
            self._log(f"[!] Não li os saldos do ERP (tentativa {tentativa} de "
                      f"{TENTATIVAS_DO_SALDO}): {motivo}")
            self._log("    A leitura dos pagamentos está guardada; tento os saldos de "
                      "novo em 1 minuto (Parar desiste).")
            self.q.put(("status", "Saldos do ERP não lidos — nova tentativa em 1 minuto..."))

    def _limpar(self):
        """A leitura de antes sai da tela ANTES da nova começar: busca que cai
        ou é parada no meio não pode deixar os números de ontem com os botões
        de gerar e de mandar acesos."""
        self.leitura = None
        self.aportes = None
        self.dia = None                  # sem dia, nenhuma edição grava nada
        self.lido = None
        self.conferencia = cf.Conferencia()
        self._nuvem_travada = passo2.SEM_NUVEM
        self._iid_pag = {}
        self._geracao += 1
        self._mostrar_nuvem("")
        self.saldos, self.fora, self.pagamentos = [], [], {}
        self._iid_aporte = {}
        self.marcas_agd, self.para_marcar_itens, self.lista = {}, None, []
        for t in self._tabelas:
            t.delete(*t.get_children())
        self._encher_agendados()
        self._mostrar_alertas("", "")
        self.mostrar_periodo("")
        self._mostrar_detalhe_saldo()
        for t in self._tabelas:
            self._ajustar_altura(t)
        for b in self._botoes_do_dia:
            b.configure(state="disabled")
        self.sicoob.ligar(False)

    def _ler_os_pagamentos(self, api, base, periodo, adiantar_ate=None):
        """A parte longa. None = não leu ou foi parada; o
        recado já está no Registro."""
        self.q.put(("status", "Lendo os pagamentos e os anexos..."))
        try:
            leitura = leitura_do_dia.ler_pagamentos(
                api, periodo.inicio, periodo.fim,
                abrir_historico=lambda: _historico(self._log),
                carregar_mapas=_carregar_mapas,
                cadastro_reembolso=reembolso.carregar(base),
                regras_fornecedor=regras_pag.carregar_fornecedores(),
                destacar=regras_pag.carregar_confirmar(),
                log=self._log,
                progresso=lambda f, t: self.q.put(("feito", (f, t))),
                cancelar=self._parar.is_set, adiantar_ate=adiantar_ate,
                prova_abertos=leitura_do_dia.ProvaDosAbertos(base),
                na_etapa=lambda nome: self.q.put(("etapa", nome)),
                # Sem chave da API, None: tudo como antes (spec de 19/11/2026, parte 3).
                ia=ia_do_dia.da_maquina(log=self._log))
        except Exception as e:                              # noqa: BLE001
            # Credenciais que a tela de Pagamentos não deu, lista que não
            # carregou: o recado de sempre, e nada na tela.
            self._log("\n" + widgets.recado_de_erro(e, "Não consegui ler os pagamentos."))
            self.q.put(("status", "Não consegui ler os pagamentos — veja o Registro."))
            return None
        if leitura.interrompida:
            self._log("\nLeitura interrompida — nada foi mostrado nem calculado. "
                      "Busque de novo.")
            self.q.put(("status", "Leitura interrompida — busque de novo."))
            return None
        return leitura

    def _t_ler(self, periodo, so_lancamentos=False, guardada=None, adiantar_ate=None):
        """`so_lancamentos` = "Reler só os lançamentos": o saldo do sistema é
        relido junto (revisão de dinheiro, 10/11/2026: baixa feita no ERP
        entre as duas leituras tira o título do a pagar E muda o saldo; saldo
        velho com a pagar novo daria aporte mínimo baixo), mas o Sicoob e o
        Controle de aportes não rodam de novo.

        `guardada` = os pagamentos de uma busca que caiu depois deles: não são
        lidos de novo, e o aviso de saldo atrasado sai sempre."""
        comeco = time.time()
        try:
            base = util.pasta_base()
            cfg = load_config(base / "config.yaml")
            mapping = AccountMapping.load(base / "mapping.yaml")
            api = self.anx.garantir_sessao(self._log)
            if guardada is None:
                leitura = self._ler_os_pagamentos(api, base, periodo, adiantar_ate)
                if leitura is None:
                    return
                self._guardada = dc.LeituraGuardada(periodo, leitura,
                                                    datetime.datetime.now())
            else:
                leitura = guardada.leitura
                self._log(f"\nContinuando de onde parou: pagamentos lidos às "
                          f"{guardada.pronta_em:%H:%M}; agora só os saldos e a nuvem.")
                # Chrome reaberto = api nova: a nuvem confere lançamentos por ela.
                if not api.capturar_credenciais(self._log):
                    raise RuntimeError("A tela de Pagamentos não carregou a lista no Chrome.")
            tempos = leitura_do_dia.resumo_dos_tempos(leitura.tempos)
            if tempos:
                self._log(f"  Tempo da leitura: {tempos}")
            self.q.put(("status", "Lendo os saldos..."))
            # Saldo que falha não joga fora a leitura já feita (19/11/2026).
            falhas, sem_sistema = [], False
            # O saldo do dia é o do BANCO (dono, 30/11/2026), que a Prova já
            # gravou; do ERP a tela só não vive sem a LISTA de contas. Com a
            # de hoje guardada, uma tentativa basta e a falha não para o dia
            # (dono, 04/12/2026: "já tem uma prova de saldo de hoje"). Só com
            # banco lido hoje e o dia de trabalho sendo hoje; na releitura não:
            # a tela de antes, com o saldo do sistema, continua valendo.
            hoje = datetime.date.today()
            conhecidas = (erp_do_dia.contas_de_hoje(base, hoje)
                          if not so_lancamentos and periodo.fim == hoje
                          and tem_banco_lido(RAIZ_SAIDA, hoje) else [])

            def _falhou(tentativa, erro):
                falhas.append(tentativa)
                if not conhecidas:
                    self._saldo_falhou(tentativa, erro)
            try:
                contas = dc.tentar_de_novo(
                    lambda: erp_do_dia.ler_e_guardar(cfg, api, log=self._log),
                    erros=(ErpError,), tentativas=1 if conhecidas else TENTATIVAS_DO_SALDO,
                    cancelar=self._parar.is_set, ao_falhar=_falhou)
            except ErpError as e:
                if not conhecidas or self._parar.is_set():
                    raise
                contas, sem_sistema = conhecidas, True
                util.log("tela_do_dia").info("Saldos do ERP não lidos; segui com as contas "
                                             "guardadas de hoje e o saldo do banco (%s)", e)
            guarda = self._guardada
            atraso = (datetime.datetime.now() - guarda.pronta_em).total_seconds()
            self.q.put(("status", "Lendo a nuvem (liberações, à mão, agendados)..."))
            # Nuvem que falha não derruba a leitura: volta `erro`, a tela fica
            # como na entrega 1 e o passo 2 trava (falha fechada).
            lido = nuvem_do_dia.ler(self._cliente_nuvem(), periodo.fim, datetime.date.today(),
                                    api=api, registro=self._registro_nuvem(), log=self._log,
                                    recem_lidos=leitura.lancamentos if guardada is None else (),
                                    em_aberto=leitura.lancamentos)
            # Como a Conciliação (`conciliacao/frame.py`): relativo à pasta base.
            modelo = base / cfg.caminhos.get("modelo", "MODELO.xlsx")
            regras = ler_regras(modelo)
            # Vão com os avisos da leitura: o `_receber_leitura` os escreve. Numa
            # CÓPIA: a guardada pode ser entregue de novo e não junta avisos.
            novos = [dc.AVISO_SEM_SISTEMA] if sem_sistema else []
            if guardada is not None:
                novos.append(dc.aviso_de_continuada(f"{guarda.pronta_em:%H:%M}"))
            elif falhas and not sem_sistema:
                novos.append(dc.aviso_de_saldo_atrasado(atraso))
            leitura = replace(leitura, avisos=novos + list(leitura.avisos),
                              lida_as=f"{guarda.pronta_em:%H:%M}" if guardada else "")
            self.q.put(("leitura", (cfg, mapping, leitura, contas, regras,
                                    periodo, modelo, lido, so_lancamentos)))
            if not sem_sistema:          # sem os saldos, o próximo Buscar ainda os pede
                self._guardada = None
            total = time.time() - comeco
            self.q.put(("status", f"Leitura pronta em {util.fmt_dur(total)}."))
            self._log(f"  Leitura pronta em {util.fmt_dur(total)}.")
            util.log("tela_do_dia").info("Leitura do dia em %d s (%s): %s", total,
                                         periodo.descrever(), tempos)
            widgets.registrar_atividade(
                "dia", "Leitura do dia", "ok", periodo.descrever(),
                {"segundos": int(total), "lancamentos": len(leitura.lancamentos),
                 "etapas": {k: int(v) for k, v in leitura.tempos.items()}})
        except Exception as e:                              # noqa: BLE001
            self._log("\n" + widgets.recado_de_erro(e, "Não consegui ler o dia."))
            # O recado amigável não dizia o motivo (21 e 22/10/2026): o tipo e
            # a mensagem no Registro, o traceback no diagnostico.log.
            self._log(dc.detalhe_do_erro(e))
            if dc.guardada_que_serve(self._guardada, periodo, datetime.datetime.now(),
                                     adiantar_ate):
                self._log(dc.recado_da_guardada(self._guardada))
            util.log("tela_do_dia").exception("Não consegui ler o dia")
            widgets.registrar_atividade("dia", "Leitura do dia", "erro", type(e).__name__,
                                        {"segundos": int(time.time() - comeco)})
            self.q.put(("status", "Não consegui ler o dia — veja o Registro."))
        finally:
            self.q.put(("ocupado", False))
            self.q.put(("botoes", "normal"))

    def _receber_leitura(self, pacote):
        (self.cfg, self.mapping, self.leitura, self.contas_erp, self.regras,
         self.periodo, self.modelo, lido, so_lancamentos) = pacote
        # A aba PF aproveita a lista de contas que o Buscar acabou de ler
        # (dono, 13/11/2026).
        try:
            if any(c.balance is not None for c in self.contas_erp):
                self.pf.receber_contas(self.contas_erp)
        except Exception as e:                              # noqa: BLE001
            self._log(f"[!] PF: não atualizei a lista de contas ({e!r})")
        self._lido_no_dia = datetime.date.today()
        if so_lancamentos:
            # O que estava na tela some agora (como o `_limpar` do Buscar faz
            # antes de ler): gravação velha não pinta a tela nova.
            self._geracao += 1
            self._iid_pag = {}
        if self._incluidos_dia != self.periodo.fim:
            self._reembolsos_incluidos, self._incluidos_dia = set(), self.periodo.fim
        self.lido, self.conferencia, self._nuvem_travada = lido, lido.conferencia, lido.erro
        lido.lido_em = datetime.datetime.now().strftime("%H:%M")
        self.marcas_agd = passo67.marcas_iniciais(lido.pendentes)
        if so_lancamentos and self._autenticacoes:
            # As provas do "Autenticar no banco" valem sobre a nuvem relida.
            self._receber_autenticacao(self._autenticacoes)
        if lido.erro:
            self._log(f"[!] {lido.erro} — liberar, editar, à mão e agendados ficam "
                      "travados até buscar de novo")
        self._mostrar_nuvem(lido.erro)
        for aviso in lido.avisos:
            self._log(f"[!] {aviso}")
        for linha in self._sem_ja_agendados(self.conferencia)[1]:
            self._log(f"[!] fora hoje: {linha}")
        caminho = ddt.caminho_do_dia(RAIZ_SAIDA, self.periodo.fim)
        try:
            self.dia, self._dia_bloqueado = ddt.ler(caminho, self.periodo.fim), ""
        except ValueError as e:
            self.dia, self._dia_bloqueado = ddt.DiaDeTrabalho(self.periodo.fim), str(e)
            self._log(f"[!] {e}\n    Os ajustes de hoje NÃO serão gravados e nada vai "
                      "para a aba Aportes até esse arquivo ser conferido (ele não é "
                      "sobrescrito).")
        for aviso in self.leitura.avisos:
            self._log(f"[!] {aviso}")
        self.mostrar_periodo(
            dc.periodo_na_tela(self.periodo, datetime.date.today(),
                                getattr(self.leitura, "adiantar_ate", None))
            + (f" · pagamentos lidos às {self.leitura.lida_as} (o que mudou depois não "
               "aparece)" if self.leitura.lida_as else ""))
        self._montar_lista()
        self._recalcular()
        # Sem apuração (nenhum lançamento a pagar), planilha, HTML e Remessa
        # não têm de onde sair; o Excel do dia sai (a pagar zero).
        self._ligar_botoes()
        motivo = dc.motivo_sem_geradores(self.leitura)
        if motivo:
            self._log(motivo)
        if so_lancamentos:
            self._log("Lançamentos e saldo do sistema relidos; Sicoob e Controle de aportes "
                      "continuam os de antes.")
            # A lista do "Marcar agendados" já montada muda com os lançamentos.
            self._remontar_para_marcar()
            self._encher_para_marcar()
            return
        self.sicoob.ler_se_faltar()
        # Ordem do dia (dono, 29/10/2026): depois dos saldos, o Controle de
        # aportes, sozinho — é dele o aviso de igualar e quem são os sócios.
        self._rodar_controle(0)

    # ------------------------------------------------- Controle de aportes
    #: Quantas vezes (de 2 s) se espera a vaga do Controle de aportes livrar.
    ESPERA_CONTROLE = 90

    def ligar_controle(self, controle) -> None:
        self.controle = controle
        controle.ouvintes.append(self._receber_controle)

    def _rodar_controle(self, tentativas: int) -> None:
        """Pede a leitura do Controle de aportes sem diálogo de "navegador
        ocupado": com a vaga dele em uso, tenta de novo a cada 2 s."""
        if self.controle is None:
            return
        try:
            motivo = self.controle.atualizar_se_livre()
        except Exception as e:                              # noqa: BLE001
            motivo = str(e) or type(e).__name__
        if motivo == "ocupado":
            if tentativas < self.ESPERA_CONTROLE:
                self.after(2000, self._rodar_controle, tentativas + 1)
            else:
                self._receber_controle([], "o navegador ficou ocupado — leia na aba "
                                           "Controle de aportes")
        elif motivo:
            self._receber_controle([], motivo)

    def _receber_controle(self, apuracoes, erro: str) -> None:
        """Na thread do Tk (ouvinte do Controle de aportes)."""
        self._apuracoes, self._erro_controle = list(apuracoes or ()), erro
        avisos = ads.avisos_de_igualar(self._apuracoes, erro)
        texto = "\n".join(f"{widgets.MARCAS_ESTADO['atencao']} {a}" for a in avisos)
        self.lbl_igualar.configure(text=texto)
        if texto:
            self.lbl_igualar.pack(fill="x", anchor="w", after=self.lbl_avisos.master)
        else:
            self.lbl_igualar.pack_forget()
        for a in avisos:
            self._log(f"[igualar] {a}")

    def _mostrar_alertas(self, erro: str, atencao: str):
        """Erro em cima, atenção embaixo; o vazio não ocupa linha."""
        for lbl, texto in ((self.lbl_alerta, erro), (self.lbl_avisos, atencao)):
            lbl.configure(text=texto)
            lbl.pack_forget()
        for lbl, texto in ((self.lbl_alerta, erro), (self.lbl_avisos, atencao)):
            if texto:
                lbl.pack(fill="x", anchor="w")

    def _mostrar_nuvem(self, erro: str):
        """O recado da nuvem que não respondeu; vazio sai do layout."""
        texto = (f"{widgets.MARCAS_ESTADO['erro']} Nuvem: {erro} — liberar, editar, "
                 "pagamento à mão, agendados e lista do diretor travados até buscar de "
                 "novo." if erro else "")
        self.lbl_nuvem.configure(text=texto)
        if texto:
            self.lbl_nuvem.pack(fill="x", anchor="w", before=self._ajuda_pag)
        else:
            self.lbl_nuvem.pack_forget()

    def mostrar_periodo(self, texto: str):
        """Sem texto, o rótulo sai do layout (não deixa linha em branco)."""
        self.lbl_periodo.configure(text=texto)
        if texto:
            self.lbl_periodo.pack(anchor="w", before=self._ajuda_pag)
        else:
            self.lbl_periodo.pack_forget()

    def _gravar_dia(self) -> bool:
        """True = gravou. Quem depende da gravação (o envio à aba Aportes)
        tem de olhar a resposta: falha calada era o próximo Buscar esquecendo
        o que foi mandado."""
        if self._dia_bloqueado:
            self._log(f"[!] dia de trabalho NÃO gravado: {self._dia_bloqueado}")
            return False
        try:
            ddt.gravar(self.dia, ddt.caminho_do_dia(RAIZ_SAIDA, self.periodo.fim))
        except Exception as e:                              # noqa: BLE001
            self._log(f"[!] não consegui gravar o dia de trabalho: {e}")
            return False
        return True

    # -------------------------------------------------------------- recálculo
    def _recalcular(self):
        """Só com leitura inteira: `_t_ler` nunca entrega a interrompida."""
        base = sd.montar_saldos(self.contas_erp, self.mapping)
        base = self.sicoob.aplicar(base, self.contas_erp, self.mapping)
        base = self.inter_do_dia.aplicar(base, self.contas_erp, self.mapping,
                                         self.sicoob._data())
        self.saldos = sd.ordenar(sd.aplicar_ajustes(base, self.dia.ajustes))
        self.pagamentos, self.fora = pg.por_conta(
            self.leitura.grupos, self.mapping, self._conferencia_que_vale(),
            participantes=getattr(self.leitura.entradas, "participantes", None))
        em_ordem = sorted(self.saldos, key=lambda ln: ln.linha)
        self.aportes = ap.montar_aportes(
            {ln.rotulo: ln.saldo_do_dia for ln in em_ordem},
            {c.rotulo: c.a_pagar for c in self.pagamentos.values()},
            self.regras, self.dia.aportes, a_mao=self.dia.a_mao,
            distribuicoes=self.dia.distribuicoes)
        self._acompanhar_reembolsos()
        self.mostrar_numeros()

    def _acompanhar_reembolsos(self):
        """Com a caixa desligada, quais reembolsos saem depende do saldo e
        dos movimentos do dia (dono, 18/11/2026). Mudou por um saldo digitado,
        o Sicoob lido, um aporte ou um movimento à mão — e não pela caixa nem
        por um Buscar novo —, a lista do «Marcar agendados» já montada é
        refeita e o Registro diz quem voltou e quem saiu (revisão de dinheiro,
        18/11/2026: senão gravaria agendado do que não saiu)."""
        caixa = bool(self.var_reembolso.get())
        conf, frases = self._sem_reembolsos() if not caixa else (None, [])
        # Compara pelos IDS (revisão de dinheiro: dois reembolsos iguais em
        # contas diferentes têm a mesma frase); a frase é só para o Registro.
        agora = geracao.ids_tirados_pela_caixa(conf) if conf is not None else frozenset()
        antes = getattr(self, "_reembolsos_vistos", None)
        # O «Incluir mesmo assim» também muda a lista, e ele tem recado próprio.
        chave = (id(self.leitura), caixa, frozenset(self._reembolsos_incluidos))
        self._reembolsos_vistos = (chave, agora)
        if antes is None or antes[0] != chave or caixa:
            return
        if agora == antes[1]:
            return
        self._log(f"Reembolso com a caixa desligada: {len(agora - antes[1])} passou(aram) "
                  f"a sair e {len(antes[1] - agora)} voltou(aram) com a mudança — "
                  "a lista do «Marcar agendados» foi refeita.")
        for linha in frases:
            self._log(f"  - fora hoje: {linha}")
        self._remontar_para_marcar()

    def mostrar_numeros(self):
        """Põe na tela o que já está em `saldos`, `pagamentos`, `fora`,
        `aportes` e `dia`. Pública porque a `ferramentas/galeria.py` monta
        esse estado com dados fictícios para fotografar a aba preenchida."""
        self._encher_saldos()
        self._encher_pagamentos()
        self._encher_aportes()
        self._encher_movimentos()
        # Sem a nuvem (a galeria monta a aba sem ela), as três ficam vazias.
        self._encher_agendados()
        self._encher_para_marcar()
        self._encher_lista()
        for t in self._tabelas:
            self._ajustar_altura(t)

    @property
    def _tabelas(self):
        return (self.t_saldos, self.t_pag, self.t_apt, self.t_mao, self.t_agd, self.t_marcar,
                self.t_lista)

    @property
    def _rotulos_do_painel(self) -> list[str]:
        return [ln.rotulo for ln in sorted(self.saldos, key=lambda ln: ln.linha)]

    def _encher_saldos(self):
        t = self.t_saldos
        selecionada = t.focus()
        t.delete(*t.get_children())
        for i, ln in enumerate(self.saldos):
            tag, frase = ln.situacao_curta()
            t.insert("", "end", iid=ln.rotulo, tags=widgets.linha_zebrada(i, tag), values=(
                ln.rotulo, sd.celula(ln.sistema, ln.ajuste_sistema),
                sd.celula(ln.banco, ln.ajuste_banco), brl(ln.diferenca),
                f"{widgets.MARCAS_ESTADO[tag]} {frase}"))
        # A linha editada continua selecionada (e o detalhe dela à vista).
        if selecionada and t.exists(selecionada):
            t.focus(selecionada)
            t.selection_set(selecionada)
        self._mostrar_detalhe_saldo()

    def _mostrar_detalhe_saldo(self):
        sel = self.t_saldos.selection()
        linha = next((ln for ln in self.saldos if sel and ln.rotulo == sel[0]), None)
        self.lbl_saldo_detalhe.configure(
            text=linha.detalhe() if linha is not None else self.DETALHE_VAZIO)

    def _encher_pagamentos(self):
        t = self.t_pag
        # A conta aberta continua aberta depois de gravar e reler.
        abertas = {t.item(i, "text") for i in t.get_children() if t.item(i, "open")}
        t.delete(*t.get_children())
        self._iid_pag = {}
        contas = sorted(self.pagamentos.values(), key=lambda c: c.linha) + list(self.fora)
        vistos = set()                   # iid único na tabela inteira
        for i, c in enumerate(contas):
            estado = ("erro" if c.motivo_fora else
                      ("atencao" if (c.bloqueados or c.ja_enviados or c.liberados or c.a_mao
                                     or getattr(c, "desmarcados", ())) else ""))
            pai = t.insert("", "end", text=c.rotulo, open=c.rotulo in abertas,
                           tags=widgets.linha_zebrada(i, estado),
                           values=dc.celulas_da_conta(c))
            # iid = a chave (id, parte_linha) (`passo2.chave_da_linha`): estável
            # entre recálculos; o id sozinho repete nas partes de um lançamento
            # dividido, e o Treeview recusa iid repetido.
            for ln in passo2.linhas_da_conta(c, i, vistos):
                t.insert(pai, "end", iid=ln.iid, text=ln.texto, tags=ln.tags, values=ln.valores)
                self._iid_pag[ln.iid] = ln

    def _encher_aportes(self):
        t = self.t_apt
        # O que o dono fechou continua fechado, e a linha que ele editou
        # continua selecionada (dono, 28/10/2026: "sempre que adiciono um
        # valor … abre de novo todas as seleções"). Na primeira vez, todas
        # abertas, como sempre.
        antes = t.get_children()
        abertas = {t.item(i, "text"): bool(t.item(i, "open")) for i in antes}
        par_selecionado = self._iid_aporte.get(t.focus())
        t.delete(*antes)
        self._iid_aporte = {}
        alertas = self.aportes.alertas
        self._mostrar_alertas(
            "\n".join(f"{widgets.MARCAS_ESTADO['erro']} {f}"
                      for tag, f in alertas if tag == "erro"),
            "\n".join(f"{widgets.MARCAS_ESTADO['atencao']} {f}"
                      for tag, f in alertas if tag != "erro"))
        for i, c in enumerate(self.aportes.contas):
            if c.sem_saldo or (c.saldo_final < 0 and c.e_mae):
                estado = "erro"
            elif c.saldo_final < 0 or c.falta_ratear > 0:
                estado = "atencao"
            else:
                estado = ""
            minimo, definido, falta, final = dc.celulas_do_aporte(c)
            texto = ("★ CONTA-MÃE · " if c.e_mae else "") + c.rotulo
            pai = t.insert("", "end", open=abertas.get(texto, True),
                           tags=widgets.linha_zebrada(i, estado), text=texto,
                           values=(minimo, "", definido, falta, final))
            sugestao = c.sugestao
            for p in c.participantes:
                peso = f"  (peso {p.peso})" if p.peso is not None else ""
                iid = t.insert(pai, "end", text=f"   {p.aportador}{peso}", values=(
                    "", brl(sugestao.get(p.aportador)), brl(c.definidos.get(p.aportador)), "", ""))
                self._iid_aporte[iid] = (c.rotulo, p.aportador)
                if (c.rotulo, p.aportador) == par_selecionado:
                    t.focus(iid)
                    t.selection_set(iid)
            if c.entra_a_mao:
                t.insert(pai, "end", text="   entra à mão",
                         values=("", "", brl(c.entra_a_mao), "", ""))
            if c.sai:
                t.insert(pai, "end", text=("   sai para as filhas" if c.e_mae
                                           else "   sai para outras contas"),
                         values=("", "", brl(-c.sai), "", ""))
            if c.distribui:
                t.insert(pai, "end", text="   distribuição de lucros",
                         values=("", "", brl(-c.distribui), "", ""))

    def _encher_movimentos(self):
        t = self.t_mao
        t.delete(*t.get_children())
        for i, (origem, destino, valor) in enumerate(self.dia.a_mao):
            t.insert("", "end", iid=f"m{i}", tags=widgets.linha_zebrada(i),
                     values=(origem or "de fora", destino, brl(valor)))
        n = len(self.dia.a_mao)
        for i, (origem, socio, valor) in enumerate(self.dia.distribuicoes):
            t.insert("", "end", iid=f"d{i}", tags=widgets.linha_zebrada(n + i),
                     values=(origem, f"{socio} (distribuição de lucros)", brl(valor)))

    # ---------------------------------------------------------------- edição
    def _janela(self, titulo):
        """Modal filha da JANELA, e não desta aba: o Enter global do app
        (`_enter_aciona`) aciona o `b1` de quem tem o foco dentro da aba, e um
        diálogo filho dela faria o Enter do "Aplicar" também buscar de novo."""
        jan = tk.Toplevel(self.winfo_toplevel())
        jan.title(titulo)
        jan.transient(self.winfo_toplevel())
        widgets.barra_de_titulo(jan)
        corpo = ttk.Frame(jan, padding=px(14))
        corpo.pack(fill="both", expand=True)
        return jan, corpo

    @staticmethod
    def _rodape(jan, corpo, botoes, aplicar):
        linha = ttk.Frame(corpo)
        linha.pack(anchor="e", pady=px((14, 0)))
        for i, (texto, papel, comando) in enumerate(botoes):
            widgets.Botao(linha, texto, papel=papel, command=comando
                          ).pack(side="left", padx=px((0 if i == 0 else 8, 0)))
        jan.bind("<Return>", aplicar)
        jan.bind("<Escape>", lambda _e: jan.destroy())
        jan.grab_set()
        # `after_idle`: o foco depende da geometria, que a janela ainda não tem
        # (o mesmo motivo do `mostrar` do app).
        jan.after_idle(lambda: TelaDoDiaFrame._focar(corpo))
        jan.wait_window()

    @staticmethod
    def _focar(corpo):
        try:
            widgets.focar_primeiro_campo(corpo)
        except tk.TclError:
            pass                         # janela fechada antes do idle

    def _pedir_valor(self, titulo, explicacao, atual="", com_motivo=True):
        """(Decimal, motivo), REMOVER ou None. Modal: é pergunta que exige resposta."""
        jan, corpo = self._janela(titulo)
        ttk.Label(corpo, text=explicacao, wraplength=px(440), justify="left").pack(anchor="w")
        v_valor, v_motivo = tk.StringVar(value=atual), tk.StringVar()
        widgets.Campo(corpo, "Valor R$", lambda p: ttk.Entry(p, textvariable=v_valor, width=18)
                      ).pack(anchor="w", pady=px((10, 0)))
        if com_motivo:
            widgets.Campo(corpo, "Motivo (opcional — ex.: simulação, aporte ainda não caiu)",
                          lambda p: ttk.Entry(p, textvariable=v_motivo, width=48)
                          ).pack(anchor="w", pady=px((10, 0)))
        resposta = {}

        def aplicar(_e=None):
            try:
                resposta["v"] = (ler_valor_editado(v_valor.get()), v_motivo.get().strip())
            except ValueError as e:
                messagebox.showwarning(titulo, str(e), parent=jan)
                return "break"
            jan.destroy()
            return "break"

        def remover():
            resposta["v"] = REMOVER
            jan.destroy()

        self._rodape(jan, corpo, (("Voltar ao original", "neutro", remover),
                                  ("Cancelar", "neutro", jan.destroy),
                                  ("Aplicar", "acao", aplicar)), aplicar)
        return resposta.get("v")

    def _clique_saldo(self, evento):
        if self.t_saldos.identify_region(evento.x, evento.y) != "cell":
            return
        iid = self.t_saldos.identify_row(evento.y)
        campo = {"#2": sd.SISTEMA, "#3": sd.BANCO}.get(self.t_saldos.identify_column(evento.x))
        self._editar_saldo(iid, campo)

    def _enter_saldo(self, _evento):
        self._editar_saldo(self.t_saldos.focus(), sd.BANCO)
        return "break"

    def _editar_saldo(self, iid, campo):
        if not iid or not campo or self.dia is None:
            return
        linha = next((ln for ln in self.saldos if ln.rotulo == iid), None)
        if linha is None:
            return
        lido = linha.sistema if campo == sd.SISTEMA else linha.banco
        resposta = self._pedir_valor(f"{iid} — saldo do {campo}",
                                     f"Lido agora: {brl(lido)}. O ajuste vale só hoje e o "
                                     "original continua visível.")
        if resposta is None:
            return
        ajustes = self.dia.ajustes.setdefault(iid, {})
        if resposta == REMOVER:
            ajustes.pop(campo, None)
        else:
            valor, motivo = resposta
            ajustes[campo] = sd.novo_ajuste(linha, campo, valor, motivo,
                                            quando=datetime.datetime.now().isoformat(timespec="minutes"))
        if not ajustes:
            self.dia.ajustes.pop(iid, None)
        self._gravar_dia()
        self._recalcular_no_lugar()

    def _duplo_aporte(self, evento):
        self._editar_aporte(self.t_apt.identify_row(evento.y))

    def _enter_aporte(self, _evento):
        self._editar_aporte(self.t_apt.focus())
        return "break"

    def _editar_aporte(self, iid):
        par = self._iid_aporte.get(iid)
        if not par or self.dia is None:
            return
        destino, aportador = par
        conta = next((c for c in self.aportes.contas if c.rotulo == destino), None)
        if conta is None:                # a tabela mudou embaixo do clique
            return
        sugerido = conta.sugestao.get(aportador)
        minimo, _definido, falta, _final = dc.celulas_do_aporte(conta)
        resposta = self._pedir_valor(
            f"Aporte · {aportador} → {destino}",
            f"Mínimo da conta: {minimo} · falta ratear: {falta}"
            + (f" · a regra sugere {brl(sugerido)}" if sugerido is not None else ""),
            com_motivo=False)
        if resposta is None:
            return
        if resposta == REMOVER or resposta[0] == 0:
            self.dia.aportes.pop((destino, aportador), None)
        elif resposta[0] < 0:
            messagebox.showwarning("Aporte", "Aporte não pode ser negativo.")
            return
        else:
            self.dia.aportes[(destino, aportador)] = resposta[0]
        self._gravar_dia()
        self._recalcular_no_lugar()

    def _recalcular_no_lugar(self):
        """Recalcula sem a página pular: a rolagem volta para onde estava
        depois que as tabelas se refazem (dono, 28/10/2026: "volta a tela
        pro meio")."""
        canvas = getattr(getattr(self, "_corpo", None), "canvas", None)
        topo = canvas.yview()[0] if canvas is not None else None
        self._recalcular()
        if topo is not None:
            def voltar():
                try:
                    canvas.yview_moveto(topo)
                except tk.TclError:
                    pass                 # aba fechada antes do idle
            self.after_idle(voltar)

    def _usar_sugestoes(self):
        if self.aportes is None:
            return
        for c in self.aportes.contas:
            for aportador, valor in c.sugestao.items():
                self.dia.aportes.setdefault((c.rotulo, aportador), valor)
        self._gravar_dia()
        self._recalcular_no_lugar()

    def _novo_movimento(self, *, de_fora: bool):
        if self.dia is None:
            return
        rotulos = self._rotulos_do_painel
        titulo = "Aporte de fora" if de_fora else "Transferência entre contas"
        jan, corpo = self._janela(titulo)
        ttk.Label(corpo, wraplength=px(440), justify="left",
                  text=("Dinheiro de fora do painel (sócio ou investidor) que entra numa "
                        "conta hoje. O HTML dos pagamentos traz a mensagem pronta para pedir "
                        "esse dinheiro." if de_fora else
                        "Dinheiro que sai de uma conta do painel e entra em outra hoje.")
                  ).pack(anchor="w")
        v_origem = tk.StringVar(value=dc.DE_FORA if de_fora else "")
        v_destino = tk.StringVar(value=(self.aportes.mae or "") if de_fora and self.aportes else "")
        v_valor = tk.StringVar()
        if not de_fora:
            widgets.Campo(corpo, "Sai de", lambda p: ttk.Combobox(
                p, textvariable=v_origem, values=rotulos, state="readonly", width=46)
                          ).pack(anchor="w", pady=px((10, 0)))
        widgets.Campo(corpo, "Entra em", lambda p: ttk.Combobox(
            p, textvariable=v_destino, values=rotulos, state="readonly", width=46)
                      ).pack(anchor="w", pady=px((10, 0)))
        widgets.Campo(corpo, "Valor R$", lambda p: ttk.Entry(p, textvariable=v_valor, width=18)
                      ).pack(anchor="w", pady=px((10, 0)))
        resposta = {}

        def aplicar(_e=None):
            try:
                resposta["v"] = dc.novo_movimento(v_origem.get(), v_destino.get(),
                                                  v_valor.get(), rotulos)
            except ValueError as e:
                messagebox.showwarning(titulo, str(e), parent=jan)
                return "break"
            jan.destroy()
            return "break"

        self._rodape(jan, corpo, (("Cancelar", "neutro", jan.destroy),
                                  ("Incluir", "acao", aplicar)), aplicar)
        if "v" not in resposta:
            return
        self.dia.a_mao.append(resposta["v"])
        self._log(f"Movimento à mão incluído: {dc.descrever_movimento(resposta['v'])}")
        self._gravar_dia()
        self._recalcular_no_lugar()

    def _nova_distribuicao(self):
        if self.dia is None:
            return
        rotulos = self._rotulos_do_painel
        titulo = "Distribuição de lucros"
        entidades = getattr(self.aba_aportes, "entidades", None) or {}
        # Quem recebe: pessoas e empresas do cadastro da aba Aportes (o
        # "Mandar" casa por ele) e as outras contas do painel; sem cadastro
        # carregado, as contas do painel ou digita-se, e o Mandar avisa se
        # não achar. A lista muda com a origem (a própria origem sai).
        aportadores = [r.aportador for r in self.regras or ()]

        def lista_para(origem):
            return dc.socios_do_cadastro(entidades, rotulos, aportadores=aportadores,
                                         origem=origem)
        socios = lista_para((self.aportes.mae or "") if self.aportes else "")
        jan, corpo = self._janela(titulo)
        ttk.Label(corpo, wraplength=px(440), justify="left",
                  text=("Lucro que sai de uma conta do painel hoje para um sócio, "
                        "investidor ou empresa sócia. Sai da conta (entra no mínimo e no "
                        "saldo final); se quem recebe é conta do painel, entra nela. O "
                        "«Mandar para a aba Aportes» a leva como Distribuição de Lucro.")
                  ).pack(anchor="w")
        v_origem = tk.StringVar(value=(self.aportes.mae or "") if self.aportes else "")
        v_socio = tk.StringVar()
        v_valor = tk.StringVar()
        widgets.Campo(corpo, "Sai de", lambda p: ttk.Combobox(
            p, textvariable=v_origem, values=rotulos, state="readonly", width=46)
                      ).pack(anchor="w", pady=px((10, 0)))
        caixa = {}

        def criar_para(p):
            caixa["para"] = ttk.Combobox(p, textvariable=v_socio, values=socios,
                                         state="readonly" if entidades else "normal", width=46)
            return caixa["para"]
        widgets.Campo(corpo, "Para (sócio, investidor ou empresa)", criar_para
                      ).pack(anchor="w", pady=px((10, 0)))

        def origem_mudou(*_a):
            novos = lista_para(v_origem.get())
            socios[:] = novos
            caixa["para"].configure(values=novos)
            if v_socio.get() not in novos:
                v_socio.set("")
        v_origem.trace_add("write", origem_mudou)
        widgets.Campo(corpo, "Valor R$", lambda p: ttk.Entry(p, textvariable=v_valor, width=18)
                      ).pack(anchor="w", pady=px((10, 0)))
        resposta = {}

        def aplicar(_e=None):
            try:
                resposta["v"] = dc.nova_distribuicao(
                    v_origem.get(), v_socio.get(), v_valor.get(), rotulos,
                    socios if entidades else None,
                    definidos=self.aportes.definidos_validos if self.aportes else None,
                    regras=self.regras, entidades=entidades)
            except ValueError as e:
                messagebox.showwarning(titulo, str(e), parent=jan)
                return "break"
            jan.destroy()
            return "break"

        self._rodape(jan, corpo, (("Cancelar", "neutro", jan.destroy),
                                  ("Incluir", "acao", aplicar)), aplicar)
        if "v" not in resposta:
            return
        self.dia.distribuicoes.append(resposta["v"])
        self._log(f"Incluída: {dc.descrever_distribuicao(resposta['v'])}")
        self._gravar_dia()
        self._recalcular_no_lugar()

    def _remover_movimento(self):
        if self.dia is None:
            return
        sel = self.t_mao.selection()
        if not sel:
            messagebox.showinfo("Movimentos à mão", "Selecione o movimento a remover.")
            return
        lista, i = ((self.dia.distribuicoes, int(sel[0][1:])) if sel[0].startswith("d")
                    else (self.dia.a_mao, int(sel[0][1:])))
        mov = lista[i]
        texto = (dc.descrever_distribuicao(mov) if lista is self.dia.distribuicoes
                 else dc.descrever_movimento(mov))
        if not messagebox.askyesno("Movimentos à mão", f"Remover {texto}?", default="no"):
            return
        del lista[i]
        self._log(f"Movimento à mão removido: {texto}")
        self._gravar_dia()
        self._recalcular_no_lugar()

    # ------------------------------------------------ passo 2 editável (nuvem)
    # Regra nenhuma mora aqui: quem decide é `passo2` / `conferencia` (puros,
    # com teste). Toda gravação e toda releitura correm FORA da thread do Tk
    # (`_na_nuvem`), e a tela só muda com o que a nuvem devolveu ao reler.
    def _cliente_nuvem(self):
        try:
            return DiaNaNuvem(sessao.token(util.pasta_base()))
        except Exception as e:                              # noqa: BLE001
            self._log(f"[!] nuvem: {e}")
            return None

    def _registro_nuvem(self):
        try:
            return registro.Registro(sessao.token(util.pasta_base()))
        except Exception:                                   # noqa: BLE001
            return None

    def _selecionada(self):
        """A `passo2.LinhaDaTabela` selecionada no passo 2, ou None."""
        sel = self.t_pag.selection()
        return self._iid_pag.get(sel[0]) if sel else None

    def _linha_erp(self, ld):
        return passo2.linha_do_id(self.leitura.grupos, ld.pagamento.id, ld.pagamento.conta_erp,
                                  getattr(ld.pagamento, "parte_linha", ""))

    def _selecao_para(self, acao, titulo, recado):
        """A linha selecionada, se ela aceita `acao` e a nuvem deixa gravar."""
        recusa = passo2.recusa_de_gravar(self._nuvem_travada, self._gravando)
        if recusa:
            messagebox.showwarning(titulo, recusa)
            return None
        if self.leitura is None or self.periodo is None:
            return None
        ld = self._selecionada()
        if ld is not None and self._so_pela_caixa(ld):
            messagebox.showinfo(titulo, "Este reembolso saiu pela caixa «Reembolso para …» do "
                                        "cartão 2. Para pagá-lo hoje, selecione e use «Incluir "
                                        "mesmo assim»; para mexer em todos, marque a caixa.")
            return None
        por = (geracao.so_pela_tela(self.conferencia, self._conferencia_que_vale(),
                                    ld.pagamento.id) if ld is not None else "")
        if por == "agendado":
            messagebox.showinfo(titulo, "Este lançamento já foi agendado em outro dia e "
                                        "espera resposta. Responda no cartão «Agendados a "
                                        "confirmar» (Não saiu… para pagar de novo) e busque "
                                        "de novo. Se já respondeu «Pago», falta só a baixa "
                                        "no Mais Controle.")
            return None
        tem_decisao = ld is not None and ld.pagamento.id in self.conferencia.decisoes
        recusa = passo2.recusa_da_selecao(ld, acao, tem_decisao, recado)
        if recusa:
            messagebox.showinfo(titulo, recusa)
            return None
        return ld

    def _na_nuvem(self, titulo, fazer, tipo="decisao", *, depois=""):
        """Grava e RELÊ fora da thread da tela (o rest espera até 20 s) e
        devolve pelo `q` ("gravou"). Nada muda na tela antes da releitura;
        enquanto grava, os botões de gravar ficam apagados (`_gravando`).
        A releitura traz TUDO da nuvem (`passo67.reler_tudo`: decisões, à
        mão, agendados, pendentes, nomes curtos, lista de ontem); o ERP não é
        relido aqui (fora da thread do navegador)."""
        if self._lendo:
            # Revisão de dinheiro (10/11/2026): gravada durante a releitura, a
            # decisão chegava antes da tela nova e sumia dela.
            messagebox.showinfo(titulo, "Espere a leitura terminar.")
            return
        recusa = passo2.recusa_de_gravar(self._nuvem_travada, self._gravando)
        if recusa:
            messagebox.showwarning(titulo, recusa)
            return
        self._gravando = True
        self._ligar_botoes()
        self.lbl.configure(text=f"{titulo}: gravando na nuvem...")
        dia, geracao_da_tela = self.periodo.fim, self._geracao
        anterior = self.lido
        lancamentos = list(self.leitura.lancamentos or ()) if self.leitura is not None else []

        def recado(e):
            base = widgets.recado_de_erro(getattr(e, "causa", None) or e, "Não gravei na nuvem.")
            return passo67.recado_do_erro(e, base, depois=depois)

        def correr():
            try:
                g = passo2.gravar_e_reler(
                    self._cliente_nuvem(), dia, fazer, recado=recado,
                    reler=lambda c, d: passo67.reler_tudo(c, d, anterior, lancamentos))
            except Exception as e:                          # noqa: BLE001
                g = passo2.Gravacao(erro=widgets.recado_de_erro(e, "Não gravei na nuvem."),
                                    travar=f"falha inesperada ao gravar ({e!r}) — busque de novo")
            self.q.put(("gravou", (titulo, tipo, geracao_da_tela, g)))
        threading.Thread(target=correr, daemon=True).start()

    def _receber_gravacao(self, titulo, tipo, geracao_da_tela, g):
        self._gravando = False
        self.lbl.configure(text="")
        if geracao_da_tela != self._geracao or self.leitura is None:
            self._log(f"[!] {titulo}: a gravação terminou depois de outra busca — "
                      "busque de novo para ver o estado da nuvem.")
            self._ligar_botoes()
            return
        pend_antes = list(self.lido.pendentes) if self.lido is not None else []
        # "Pago" em lote que parou no meio: QUAIS já entraram (favorecido e valor).
        parcial = (passo67.registro_do_parcial(pend_antes, g.gravado)
                   if g.erro and tipo == "respondido" else [])
        if g.travar:
            # Sem reler, o que está na tela pode estar velho: limpa e pede busca.
            self._log(f"[!] {titulo}: {g.travar}")
            for linha in parcial:
                self._log(f"  {linha}")
            self._limpar()
            self._ligar_botoes()         # sem leitura: só o Buscar volta
            self.lbl.configure(text="Busque de novo — a nuvem não foi relida.")
            messagebox.showwarning(titulo, "\n\n".join(filter(None, [
                g.erro, ("A gravação foi aceita pela nuvem." if g.gravado is not None
                         and not g.erro else ""),
                f"{g.travar}.\nA tela foi limpa para não mostrar número velho."])))
            return
        # Decisão (a): a releitura é a da nuvem INTEIRA (`passo67.reler_tudo`).
        lido = g.conferencia
        anteriores = self.lido.pendentes if self.lido is not None else ()
        self.lido, self.conferencia = lido, lido.conferencia
        self.marcas_agd = passo67.marcas_iniciais(lido.pendentes, self.marcas_agd, anteriores)
        self._montar_lista()
        self._recalcular_no_lugar()               # passo 2, aportes e (mostrar_numeros) agendados/lista
        self._remontar_para_marcar()
        self._encher_para_marcar()
        self._ligar_botoes()
        if g.erro:
            self._log(f"[!] {titulo}: {g.erro}")
            for linha in parcial:
                self._log(f"  {linha}")
            messagebox.showwarning(titulo, g.erro)
            return
        self._log(f"{titulo}: gravado na nuvem.")
        if tipo == "agendados":
            resumo = passo67.resumo_da_marcacao(g.gravado)
            for linha in resumo:
                self._log(f"  {linha}")
            if len(resumo) > 1:          # as repetidas (já marcadas): recado, não erro
                messagebox.showinfo(titulo, resumo[1])
        elif tipo == "respondido":
            for linha in passo67.registro_das_respostas(pend_antes, g.gravado):
                self._log(f"  {linha}")

    def _so_pela_caixa(self, ld) -> bool:
        return geracao.so_pela_caixa(self.conferencia, self._conferencia_que_vale(),
                                     ld.pagamento.id)

    def _incluir_reembolso(self, ld) -> None:
        """Põe de volta UM reembolso que a caixa desligada tirou (dono,
        10/11/2026: "alguns reembolsos o JV ou o JC pedem para incluir,
        outros não"). Só da memória da tela, como a caixa: nada vai à nuvem.
        Se a linha também estiver bloqueada, ela volta como bloqueada, e o
        «Incluir mesmo assim» seguinte é o de sempre (com motivo)."""
        p = ld.pagamento
        n = cf.partes_de(p)
        partes = (f" Lançamento dividido em {n} boletos: entram as {n} partes."
                  if n else "")
        if not messagebox.askyesno("Incluir mesmo assim",
                                   f"{passo2.descricao_de(p)}\n\nIncluir este reembolso "
                                   f"hoje? Os outros continuam fora.{partes}", default="no"):
            return
        self._reembolsos_incluidos.add(str(p.id))
        self._log(f"Reembolso incluído hoje: {passo2.descricao_de(p)}")
        self._recalcular_reembolsos()

    def _liberar(self):
        titulo = "Incluir mesmo assim"
        ld = self._selecionada()
        if (ld is not None and self.leitura is not None and not self._gravando
                and self._so_pela_caixa(ld)):
            self._incluir_reembolso(ld)
            return
        ld = self._selecao_para(passo2.A_LIBERAR, titulo,
                                "Selecione um bloqueado ou um já enviado.")
        if ld is None:
            return
        linha = self._linha_erp(ld)
        recusa = passo2.recusa_de_liberar(linha)
        if recusa:
            messagebox.showinfo(titulo, recusa[:1].upper() + recusa[1:] + ".")
            return
        if not passo2.pode_liberar(linha):
            messagebox.showinfo(titulo, "Esta linha não se libera aqui (já vai sair): "
                                        "resolva no ERP ou na Remessa.")
            return
        motivo = janelas.pedir_motivo(self, titulo, f"{passo2.descricao_de(ld.pagamento)}\n"
                                                    f"Bloqueado por: {linha.situacao}")
        if motivo is None:
            return
        # Decisão (a): DEPOIS do motivo, o "tem certeza?" do já enviado e do
        # favorecido fora dos Contatos — a única trava contra pagar em dobro
        # pelo HTML.
        certeza = passo2.certeza_ao_liberar(linha)
        if certeza and not messagebox.askyesno(titulo, certeza, default="no"):
            return
        dia = self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.registrar_decisao(
            dia, alvo=linha.id, conta=linha.conta, acao=cf.LIBERAR, motivo=motivo))

    def _desmarcar(self):
        titulo = "Desmarcar"
        ld = self._selecionada()
        if ld is not None and ld.tipo == passo2.MAO:
            messagebox.showinfo(titulo, "Pagamento à mão não se desmarca: use «Remover à mão».")
            return
        if (ld is not None and str(ld.pagamento.id) in self._reembolsos_incluidos
                and not self.var_reembolso.get()):
            # O incluído um a um volta para fora do mesmo jeito: só na tela.
            self._reembolsos_incluidos.discard(str(ld.pagamento.id))
            self._recalcular_reembolsos()
            d = self._conferencia_que_vale().decisoes.get(str(ld.pagamento.id))
            if d is not None and d.desmarcado:
                self._log(f"Reembolso tirado de novo: {passo2.descricao_de(ld.pagamento)}")
                return
            # A conta passou a cobrir o dia: com a caixa desligada o reembolso
            # dela FICA (revisão de dinheiro, 18/11/2026). Tirar este é o
            # Desmarcar de sempre, que segue abaixo e vai à nuvem.
            self._log(f"Esta conta paga o dia com os reembolsos, e a caixa não o tira: "
                      f"{passo2.descricao_de(ld.pagamento)}")
        ld = self._selecao_para(passo2.A_DESMARCAR, titulo,
                                "Selecione um pagamento que vai sair.")
        if ld is None:
            return
        motivo = janelas.pedir_motivo(self, titulo, f"{passo2.descricao_de(ld.pagamento)}\n"
                                                    + passo2.texto_do_desmarcar(ld.pagamento),
                                      obrigatorio=False)
        if motivo is None:
            return
        p, dia = ld.pagamento, self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.registrar_decisao(
            dia, alvo=p.id, conta=p.conta_erp, acao=cf.DESMARCAR, motivo=motivo))

    def _remover_a_mao(self):
        titulo = "Remover à mão"
        ld = self._selecao_para(passo2.A_REMOVER, titulo, "Selecione um pagamento à mão.")
        if ld is None:
            return
        motivo = janelas.pedir_motivo(self, titulo, f"{passo2.descricao_de(ld.pagamento)}\n"
                                                    "Sai da tela e do HTML.")
        if motivo is None:
            return
        p, dia = ld.pagamento, self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.registrar_decisao(
            dia, alvo=p.id, conta=p.conta_erp, acao=cf.REMOVER_A_MAO, motivo=motivo))

    def _desfazer(self):
        titulo = "Desfazer"
        ld = self._selecao_para(passo2.A_DESFAZER, titulo,
                                "Selecione uma linha liberada, desmarcada ou editada.")
        if ld is None:
            return
        p = ld.pagamento
        if not messagebox.askyesno(titulo, f"Desfazer o que foi decidido para "
                                           f"{passo2.descricao_de(p)}?\n\nLiberação, "
                                           "desmarcação e edições saem: volta a ser o que "
                                           "o ERP diz.", default="no"):
            return
        dia = self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.registrar_decisao(
            dia, alvo=p.id, conta=p.conta_erp, acao=cf.DESFAZER))

    def _editar(self):
        titulo = "Editar o pagamento"
        ld = self._selecao_para(passo2.A_EDITAR, titulo,
                                "Selecione um pagamento que vai sair, liberado ou bloqueado. "
                                "(À mão não se edita: remova e lance de novo.)")
        if ld is None:
            return
        ident, conta = ld.pagamento.id, ld.pagamento.conta_erp
        registro_erp = (geracao.registro_atual(self.leitura.resultado, ident,
                                               getattr(ld.pagamento, "parte_linha", ""))
                        if self.leitura.resultado is not None else None)
        if registro_erp is None:
            messagebox.showinfo(titulo, "Não achei este lançamento na apuração — busque de novo.")
            return
        # O diálogo abre com o que VALE hoje (o ERP + as edições já gravadas);
        # o `antes` continua o do ERP. Digitar o valor do ERP de volta é uma
        # mudança como outra qualquer.
        iniciais = passo2.valores_iniciais(registro_erp, conta)
        mostrados = passo2.valores_para_editar(registro_erp, conta,
                                               self.conferencia.decisoes.get(ident))
        escolhido = {}

        def validar(r):
            campos = passo2.campos_da_edicao(mostrados, r["campos"])
            erro = passo2.validar_edicao_da_tela(registro_erp, campos, r["motivo"])
            if not erro:
                escolhido["campos"] = campos
            return erro

        r = janelas.pedir_edicao(self, mostrados, explicacao=passo2.descricao_de(ld.pagamento),
                                 validar=validar)
        if r is None or "campos" not in escolhido:
            return
        campos = escolhido["campos"]
        pergunta = passo2.pergunta_do_valor(registro_erp, campos)
        if pergunta and not messagebox.askyesno(titulo, pergunta, default="no"):
            return
        if "descricao" in campos:
            aviso = cf.aviso_de_casamento({**registro_erp, "descricao_editada": campos["descricao"]},
                                          conta)
            if aviso and not messagebox.askyesno(titulo, aviso + "\n\nGravar assim mesmo?",
                                                 default="no"):
                return
        antes, dia = passo2.antes_da_edicao(iniciais, campos), self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.registrar_decisao(
            dia, alvo=ident, conta=conta, acao=cf.EDITAR, motivo=r["motivo"], campos=campos,
            antes=antes, corrigir_no_erp=r["corrigir_no_erp"]))

    def _novo_a_mao(self):
        titulo = "Pagamento à mão"
        recusa = passo2.recusa_de_gravar(self._nuvem_travada, self._gravando)
        if recusa:
            messagebox.showwarning(titulo, recusa)
            return
        if self.leitura is None or self.periodo is None:
            return
        contas = passo2.contas_para_a_mao(self.contas_erp, self.mapping, self.leitura.grupos)
        ids, existentes = passo2.ids_do_dia(self.leitura.grupos), self.conferencia.a_mao

        def montar(r):
            link = r.get("link") or ""
            erro = passo2.recado_do_link(link, r.get("lido"), lancamento_do_erp.id_do_link(link))
            if erro:
                return None, erro
            return cf.nova_a_mao(conta=r["conta"], valor_texto=r["valor"],
                                 descricao=r["descricao"], motivo=r["motivo"],
                                 contas=set(contas), lido=r["lido"] if link.strip() else None,
                                 tipo=r["tipo"], dados=r["dados"], favorecido=r["favorecido"],
                                 ids_do_dia=ids, a_mao_existentes=existentes)

        try:
            dados = janelas.pedir_a_mao(self, contas, self._ler_link,
                                        validar=lambda r: montar(r)[1])
        finally:
            self._ao_ler_link = None
        if dados is None:
            return
        linha, erro = montar(dados)
        if erro:
            messagebox.showwarning(titulo, erro)
            return
        # Lançamento que já está no dia, ou em aberto desconhecido: pergunta.
        pergunta = linha.pop("pergunta", "")
        if pergunta and not messagebox.askyesno(titulo, pergunta, default="no"):
            return
        if not linha.get("lancamento_id") and not messagebox.askyesno(
                titulo, "Sem o link do lançamento, o Anexar não tem o que casar depois. "
                        "Gravar assim mesmo?", default="no"):
            return
        dia = self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.registrar_a_mao(dia, linha), "a_mao")

    def _ler_link(self, texto, ao_ler):
        ident = lancamento_do_erp.id_do_link(texto)
        if not ident:
            ao_ler(None, "Isto não parece o link de um lançamento do Mais Controle.")
            return
        if self.anx.avisar_se_ocupado("ler o lançamento", aba=self):
            ao_ler(None, "O navegador está ocupado — tente de novo daqui a pouco.")
            return
        self._ao_ler_link = ao_ler
        self.anx.submeter("Pagamentos do dia — ler lançamento", self._t_ler_link, ident, dona=self)

    def _t_ler_link(self, ident):
        try:
            conhecidos = self.leitura.lancamentos if self.leitura is not None else ()
            # Aba do ERP fechada: reabre pelo `garantir_sessao` e lê UMA vez de novo.
            lido = lancamento_do_erp.ler_pela_aba(lambda: self.anx.garantir_sessao(self._log),
                                                  ident, conhecidos, log=self._log)
            self.q.put(("link_lido", (lido, "")))
        except lancamento_do_erp.AbaDoErpFechada as e:
            self.q.put(("link_lido", (None, f"Não li o lançamento.\n\n{e}")))
        except Exception as e:                              # noqa: BLE001
            self.q.put(("link_lido", (None, widgets.recado_de_erro(e, "Não li o lançamento."))))

    # ------------------------------- agendados a confirmar, passos 6 e 7 (nuvem)
    # Regra nenhuma mora aqui: quem decide é `passo67` / `agendados` /
    # `lista_diretor` (puros, com teste). Gravar passa por `_na_nuvem`.
    @property
    def _lendo(self) -> bool:
        """Do clique em Buscar/Reler até a mensagem "botoes" normal do fim do
        `_t_ler` (que vem DEPOIS da "leitura" na fila). O `worker.done()` não
        serve: ele ainda roda o `finally` quando a tela já recebeu tudo."""
        return self._lendo_marca

    def _pode_gravar(self, titulo) -> bool:
        if self._lendo:
            messagebox.showinfo(titulo, "Espere a leitura terminar.")
            return False
        recusa = passo2.recusa_de_gravar(self._nuvem_travada, self._gravando)
        if recusa:
            messagebox.showwarning(titulo, recusa)
            return False
        return self.leitura is not None and self.lido is not None and self.periodo is not None

    def _encher_agendados(self):
        t = self.t_agd
        t.delete(*t.get_children())
        pendentes = self.lido.pendentes if self.lido is not None else []
        for i, ln in enumerate(passo67.linhas_agendados(pendentes, self.marcas_agd)):
            t.insert("", "end", iid=ln.iid, values=ln.valores,
                     tags=widgets.linha_zebrada(i, ln.tags[0] if ln.tags else ""))
        self.lbl_agd_resumo.configure(text=passo67.resumo_agendados(pendentes, self.marcas_agd))
        # O cartão fica sempre; vazio, diz o que fazer.
        if pendentes:
            self.lbl_agd_vazio.pack_forget()
        else:
            self.lbl_agd_vazio.configure(
                text="Nenhum agendado esperando resposta." if self.lido is not None
                else "Clique em Buscar: os agendados que esperam resposta aparecem "
                     "aqui, e o «Autenticar no banco» confere no Sicoob o que já foi pago.")
            self.lbl_agd_vazio.pack(fill="x", anchor="w")

    def _receber_autenticacao(self, autenticacoes) -> None:
        """O resultado do "Autenticar no banco" (na thread do Tk): a situação
        de cada pendente refeita com a prova do banco, e o que passou a ser
        provado nasce marcado. Nada vai à nuvem: o "Pago" continua do dono."""
        if self.lido is None or not autenticacoes:
            return
        self._autenticacoes = autenticacoes
        antes = self.lido.pendentes
        self.lido = _nd.com_provas_do_banco(self.lido, autenticacoes)
        self.marcas_agd = au.marcas_com_provas(self.marcas_agd, antes, self.lido.pendentes)
        self._encher_agendados()
        self._ajustar_altura(self.t_agd)

    def _clique_agd(self, evento):
        t = self.t_agd
        if t.identify_region(evento.x, evento.y) == "cell" and t.identify_column(evento.x) == "#1":
            self._alternar_agd(t.identify_row(evento.y))

    def _marcar_provados(self):
        if self.lido is None:
            return
        self.marcas_agd = passo67.marcar_provados(self.lido.pendentes, self.marcas_agd)
        self._encher_agendados()

    def _alternar_agd(self, iid):
        if not iid or self.lido is None:
            return
        self.marcas_agd = passo67.alternar(self.marcas_agd, int(iid))
        self._encher_agendados()
        if self.t_agd.exists(iid):
            self.t_agd.selection_set(iid)
            self.t_agd.focus(iid)

    def _responder(self, resposta):
        nomes = {"pago": "Pago", "nao_saiu": "Não saiu", "reagendado": "Reagendado"}
        titulo = f"Agendados a confirmar — {nomes[resposta]}"
        if not self._pode_gravar(titulo):
            return
        pend = self.lido.pendentes
        if resposta == "pago":
            itens = passo67.pagos_marcados(pend, self.marcas_agd)
            recusa = passo67.recusa_de_pagar(itens)
            if recusa:
                messagebox.showinfo(titulo, recusa)
                return
            # Sempre pergunta, com favorecido, valor e a prova (e a hora dela).
            pergunta = passo67.pergunta_ao_pagar(pend, self.marcas_agd, self.lido.provas_de)
            if not messagebox.askyesno(titulo, pergunta, default="no"):
                return
            self._na_nuvem(titulo, lambda c: ("pago", passo67.responder_pagos(c, itens)),
                           "respondido")
            return
        sel = self.t_agd.selection()
        ident = int(sel[0]) if sel else None
        if ident is None:
            messagebox.showinfo(titulo, "Selecione um agendado da lista.")
            return
        r = janelas.pedir_resposta(self, titulo, com_data=resposta == "reagendado")
        if r is None:
            return
        motivo, nova_data = r
        recusa = passo67.recusa_da_resposta(pend, ident, resposta, motivo, nova_data,
                                            datetime.date.today())
        if recusa:
            messagebox.showwarning(titulo, recusa)
            return
        self._na_nuvem(titulo, lambda c: (resposta, passo67.responder_um(
            c, ident, resposta, motivo=motivo, nova_data=nova_data)), "respondido")

    # passo 6
    def _novos_para_marcar(self):
        # A linha digitável e a descrição colada vão na foto: é o que o
        # "Autenticar no banco" procura nos comprovantes (`autenticar`).
        try:
            do_html = agd.dados_do_html(self._resultado_que_sai())
        except Exception:                                   # noqa: BLE001
            util.log("tela_do_dia").exception("dados do HTML para a foto do agendado")
            do_html = {}
        return agd.para_marcar(self.pagamentos, self.fora, self.leitura.lancamentos,
                               self._conferencia_que_vale(), {a.alvo for a in self.lido.agendados_hoje},
                               do_html=do_html)

    def _montar_para_marcar(self):
        if not self._pode_gravar("Marcar agendados"):
            return
        self.para_marcar_itens = self._novos_para_marcar()
        self._encher_para_marcar()
        self._ajustar_altura(self.t_marcar)
        if not self.para_marcar_itens:
            self._log("Marcar agendados: nada sai hoje.")

    def _remontar_para_marcar(self):
        """Depois de reler: a lista nova, com o desmarcado pelo dono guardado."""
        if self.para_marcar_itens is None or self.leitura is None or self.lido is None:
            return
        self.para_marcar_itens = passo67.remontar_para_marcar(self._novos_para_marcar(),
                                                              self.para_marcar_itens)

    def _encher_para_marcar(self):
        t = self.t_marcar
        t.delete(*t.get_children())
        for i, ln in enumerate(passo67.linhas_para_marcar(self.para_marcar_itens or ())):
            t.insert("", "end", iid=ln.iid, values=ln.valores,
                     tags=widgets.linha_zebrada(i, ln.tags[0] if ln.tags else ""))

    def _clique_marcar(self, evento):
        t = self.t_marcar
        if t.identify_region(evento.x, evento.y) == "cell" and t.identify_column(evento.x) == "#1":
            self._alternar_marcar(t.identify_row(evento.y))

    def _alternar_marcar(self, iid):
        if not iid or self.para_marcar_itens is None:
            return
        self.para_marcar_itens, recado = passo67.alternar_para_marcar(self.para_marcar_itens,
                                                                      int(iid))
        if recado:
            messagebox.showinfo("Marcar agendados", recado)
            return
        self._encher_para_marcar()
        if self.t_marcar.exists(iid):
            self.t_marcar.selection_set(iid)
            self.t_marcar.focus(iid)

    def _gravar_agendados(self):
        titulo = "Gravar agendados"
        if not self._pode_gravar(titulo):
            return
        recusa = passo67.recusa_de_marcar(self.para_marcar_itens)
        if recusa:
            messagebox.showinfo(titulo, recusa)
            return
        linhas, dia = agd.linhas_para_nuvem(self.para_marcar_itens), self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.marcar_agendados(dia, linhas), "agendados")

    # passo 7
    def _montar_lista(self):
        """A lista de HOJE; a ordem que o dono já arrumou vale sobre a de ontem."""
        if self.lido is None or self.mapping is None:
            self.lista = []
            return

        def rotulo(conta):
            achado = self.mapping.resolve_label(conta)
            return achado.label if achado else conta
        try:
            self.lista = passo67.montar_lista(self.lido.agendados_hoje, rotulo,
                                              self.lido.nomes_curtos, self.lido.lista_anterior,
                                              atual=self.lista)
        except ValueError as e:
            self.lista = []
            self._log(f"[!] lista do diretor: {e}")

    def _indice_lista(self):
        sel = self.t_lista.selection()
        try:
            i = int(sel[0]) if sel else None
        except ValueError:
            return None
        return i if i is not None and 0 <= i < len(self.lista) else None

    def _encher_lista(self, selecionar=None):
        t = self.t_lista
        t.delete(*t.get_children())
        for i, ln in enumerate(self.lista):
            t.insert("", "end", iid=str(i), tags=widgets.linha_zebrada(
                         i, "atencao" if ln.sem_nome_curto else ""),
                     values=((f"{ln.ordinal}º" if ln.ordinal else "")
                             + (" ✓" if ln.rotulo in self._copiadas else ""),
                             f"~ {ln.nome}" if ln.sugerido else ln.nome, brl(ln.valor)))
        if selecionar is not None:
            i = next((n for n, ln in enumerate(self.lista) if ln.rotulo == selecionar), None)
            if i is not None:
                t.selection_set(str(i))
                t.focus(str(i))
        self._ligar_lista()

    def _lista_mover(self, delta):
        i = self._indice_lista()
        if not passo67.pode_mover(self.lista, i, delta):
            return
        rotulo = self.lista[i].rotulo
        self.lista = ldr.mover(self.lista, i, delta)
        self._encher_lista(selecionar=rotulo)

    def _lista_ordinal(self):
        i = self._indice_lista()
        if i is None:
            return
        rotulo = self.lista[i].rotulo
        self.lista = ldr.alternar_ordinal(self.lista, i)
        self._encher_lista(selecionar=rotulo)

    def _nome_curto(self):
        titulo = "Nome curto da conta"
        if not self._pode_gravar(titulo):
            return
        i = self._indice_lista()
        if i is None:
            messagebox.showinfo(titulo, "Selecione uma linha da lista do diretor.")
            return
        rotulo, nomes = self.lista[i].rotulo, self.lido.nomes_curtos
        atual = nomes.get(rotulo) or (self.lista[i].nome if self.lista[i].sugerido else "")
        while True:
            nome = janelas.pedir_nome_curto(self, rotulo, atual)
            if nome is None:
                return
            erro = passo67.validar_nome_curto(nome, rotulo, nomes, self.lista)
            if not erro:
                break
            messagebox.showwarning(titulo, erro)
            atual = nome
        nome = nome.strip()
        if nome == nomes.get(rotulo):
            return
        self._na_nuvem(titulo, lambda c: c.gravar_nome_curto(rotulo, nome), "nome_curto")

    def _gravar_sugestoes(self):
        """Grava de uma vez os nomes sugeridos («~») da lista, num pedido só."""
        titulo = "Gravar sugestões"
        if not self._pode_gravar(titulo):
            return
        pares = passo67.sugestoes_a_gravar(self.lista)
        if not pares:
            return
        lista = "\n".join(f"{n}  ←  {r}" for r, n in pares)
        if not messagebox.askyesno(
                titulo, f"Gravar {len(pares)} nome(s) curto(s) sugerido(s)?\n\n{lista}",
                default="yes"):
            return
        self._na_nuvem(titulo, lambda c: c.gravar_nomes_curtos(pares), "nome_curto")

    def _copiar_lista(self):
        titulo = "Lista do diretor"
        if not self._pode_gravar(titulo):
            return
        recusa = passo67.recusa_de_copiar(self.lista)
        if recusa:
            messagebox.showinfo(titulo, recusa)
            return
        texto = ldr.texto_whatsapp(self.lista)
        # Clipboard só na thread da tela; a gravação vai depois, para a
        # sugestão de amanhã — falhar nela não desfaz a cópia.
        self.clipboard_clear()
        self.clipboard_append(texto)
        self._log("Lista copiada — cole no WhatsApp.")
        ordem, dia = ldr.para_nuvem(self.lista), self.periodo.fim
        self._na_nuvem(titulo, lambda c: c.gravar_lista(dia, ordem, texto), "lista",
                       depois="A lista JÁ foi copiada; o que se perdeu é só a sugestão de "
                              "ordem de amanhã.")

    @property
    def _copiadas(self) -> set:
        """As copiadas valem só para o dia de trabalho em que foram copiadas
        (outro Buscar no mesmo dia não as apaga)."""
        dia = self.periodo.fim if self.periodo is not None else None
        if dia != self._copiadas_dia:
            self._copiadas_do_dia, self._copiadas_dia = set(), dia
        return self._copiadas_do_dia

    def _copiar_uma(self, *, proxima: bool):
        """Copia a mensagem de UMA conta (a selecionada, ou a próxima ainda não
        copiada) e marca ✓. A primeira cópia do dia grava a lista na nuvem,
        como o «Copiar para o WhatsApp» (a sugestão de ordem de amanhã)."""
        titulo = "Lista do diretor"
        if not self._pode_gravar(titulo):
            return
        i = (ldr.proxima_a_copiar(self.lista, self._copiadas) if proxima
             else self._indice_lista())
        if i is None:
            messagebox.showinfo(titulo, "Todas as contas já foram copiadas." if proxima
                                else "Selecione uma linha da lista do diretor.")
            return
        recusa = passo67.recusa_de_copiar([self.lista[i]])
        if recusa:
            messagebox.showinfo(titulo, recusa)
            return
        texto = ldr.mensagens_whatsapp(self.lista)[i]
        self.clipboard_clear()
        self.clipboard_append(texto)
        rotulo = self.lista[i].rotulo
        primeira = not self._copiadas
        self._copiadas.add(rotulo)
        falta = sum(1 for ln in self.lista if ln.rotulo not in self._copiadas)
        self._log(f"Copiada: {texto.splitlines()[-1]} — cole no WhatsApp"
                  + (f" ({falta} falta(m))." if falta else " (era a última)."))
        self._encher_lista(selecionar=rotulo)
        if primeira and not passo67.recusa_de_copiar(self.lista):
            ordem, dia = ldr.para_nuvem(self.lista), self.periodo.fim
            completo = ldr.texto_whatsapp(self.lista)
            self._na_nuvem(titulo, lambda c: c.gravar_lista(dia, ordem, completo), "lista",
                           depois="A linha JÁ foi copiada; o que se perdeu é só a sugestão "
                                  "de ordem de amanhã.")

    # ----------------------------------------------------------------- gerar
    def _ocupado(self, titulo) -> bool:
        if self.worker and not self.worker.done():
            messagebox.showinfo(titulo, "Espere a leitura em andamento terminar.")
            return True
        if self._gravando:
            # Gerar no meio da gravação sairia com a decisão de antes.
            messagebox.showinfo(titulo, "Espere a gravação na nuvem terminar.")
            return True
        return False

    def _pode_gerar(self, titulo) -> bool:
        """Planilha, HTML e Remessa: só com a apuração inteira (M2)."""
        if self._ocupado(titulo):
            return False
        motivo = dc.motivo_sem_geradores(self.leitura)
        if motivo:
            messagebox.showinfo(titulo, motivo)
            return False
        # Nuvem que FALHOU: as decisões do dono não estão aplicadas.
        pergunta = passo2.pergunta_ao_gerar(self._nuvem_travada)
        if pergunta and not messagebox.askyesno(titulo, pergunta, default="no"):
            return False
        return True

    def _resultado_que_sai(self):
        """Planilha, HTML e (sem os à mão) remessa: o da Remessa com as
        decisões do dono. Conferência vazia (nuvem fora) = entrega 1."""
        return geracao.resultado_da_tela(self.leitura.entradas, self.leitura.grupos,
                                         self._conferencia_que_vale())

    def _rotulo_do_painel(self, conta_erp) -> str:
        row = self.mapping.resolve_label(conta_erp) if self.mapping else None
        return row.label if row is not None else ""

    def _conferencia_que_vale(self):
        """A da nuvem, com os reembolsos tirados quando a caixa está desligada
        e os lançamentos já agendados em outro dia (`geracao.sem_ja_agendados`)."""
        return self._sem_ja_agendados(self._sem_reembolsos()[0])[0]

    def _sem_ja_agendados(self, conferencia):
        if self.lido is None or self.periodo is None:
            return conferencia, []
        return geracao.sem_ja_agendados(conferencia, self.lido.pendentes, self.periodo.fim,
                                        self.lido.pagos_sem_baixa)

    def _ids_que_nao_saem(self) -> set:
        """O que não pode sair por fora da tela (HTML da pessoa física e a
        Remessa que reapura): o já agendado noutro dia, o "Pago" sem baixa e o
        que o dono desmarcou — este também, porque a trava pula o desmarcado."""
        conf = self._sem_ja_agendados(self.conferencia)[0]
        return {alvo for alvo, d in conf.decisoes.items() if d.desmarcado}

    def _sem_reembolsos(self, ficam=None):
        """(conferência que vale, quem a caixa tirou). Com a caixa desligada,
        o reembolso sai SÓ das contas que precisam de aporte com ele dentro
        (dono, 18/11/2026); `ficam` recebe os que ficaram por ter saldo."""
        if self.var_reembolso.get() or self.leitura is None:
            return self.conferencia, []
        cobrem = self._contas_que_cobrem_com_reembolso()
        return geracao.sem_reembolsos(self.conferencia, self.leitura.grupos,
                                      self._pessoas_reembolso,
                                      getattr(self.leitura, "entradas", None),
                                      incluidos=self._reembolsos_incluidos,
                                      ficam_nas_contas=cobrem,
                                      rotulo_da_conta=self._rotulo_que_cobre,
                                      ficam=ficam)

    def _rotulo_que_cobre(self, conta_erp) -> str:
        """O rótulo do painel da conta, ou "" para a conta que o painel
        ignora: aí o reembolso sai, como antes (revisão de dinheiro)."""
        if self.mapping is not None and self.mapping.is_ignored(conta_erp):
            return ""
        return self._rotulo_do_painel(conta_erp)

    def _contas_que_cobrem_com_reembolso(self):
        """As contas do painel que pagam o dia com TODOS os reembolsos dentro
        — a mesma conta do cartão 3, com a conferência da nuvem (sem a
        caixa). Sem saldos ou sem painel ainda, None: sai de todas, como
        antes da regra."""
        if not self.saldos or self.mapping is None or self.dia is None:
            return None
        return geracao.contas_que_cobrem_com_reembolso(
            self.leitura.grupos, self.mapping, self.conferencia, self.saldos,
            self.regras, self.dia,
            participantes=getattr(self.leitura.entradas, "participantes", None))

    def _trocar_reembolso(self):
        nomes = " e ".join(self._pessoas_reembolso)
        self._log(f"Reembolso para {nomes}: "
                  + ("entra hoje." if self.var_reembolso.get()
                     else "desligado nas contas que precisam de aporte — lá as linhas "
                          "saem da tela, do HTML, da planilha e da remessa."))
        ficam = []
        for linha in self._sem_reembolsos(ficam)[1]:
            self._log(f"  - fora hoje: {linha}")
        for linha in ficam:
            self._log(f"  - fica (a conta paga sem aporte): {linha}")
        if self._reembolsos_incluidos and not self.var_reembolso.get():
            self._log(f"  ({len(self._reembolsos_incluidos)} incluído(s) um a um continuam hoje)")
        self._recalcular_reembolsos()

    def _recalcular_reembolsos(self):
        if self.dia is not None and self.leitura is not None and self.mapping is not None:
            self._recalcular_no_lugar()
            # A lista do "Marcar agendados" já montada também muda (revisão
            # de dinheiro, 28/10/2026): senão gravaria agendado para o
            # reembolso que não saiu, ou deixaria sem o que voltou a sair.
            self._remontar_para_marcar()
            self._encher_para_marcar()

    def _pasta_pagamentos(self):
        pasta = util.pasta_base() / "Pagamentos do dia"
        pasta.mkdir(parents=True, exist_ok=True)
        return pasta

    def _gerar_excel(self):
        titulo = "Excel do dia"
        if self._ocupado(titulo):
            return
        exigir = bool(self.cfg and self.cfg.exigir_todos_os_saldos)
        motivo = dc.motivo_sem_excel(self.leitura, self.saldos, exigir)
        if motivo:
            self._log(f"\nO EXCEL DO DIA NÃO FOI GERADO\n{motivo}")
            messagebox.showwarning(titulo, motivo)
            return
        agora = dc.pergunta_saldo_de_agora(self.periodo,
                                           self._lido_no_dia or datetime.date.today())
        if agora and not messagebox.askyesno(titulo, agora, default="no"):
            return
        sem_saldo = sorted(dc.contas_sem_saldo(self.saldos))
        if sem_saldo and not messagebox.askyesno(
                titulo, "Sem o saldo do sistema: " + ", ".join(sem_saldo)
                        + ".\n\nGerar o Excel assim mesmo? A célula do saldo fica vazia.",
                default="no"):
            return
        mae = next((c for c in self.aportes.contas if c.e_mae), None)
        if mae and not mae.sem_saldo and mae.saldo_final < 0 and not messagebox.askyesno(
                titulo, f"A conta-mãe fecha NEGATIVA ({brl(mae.saldo_final)}). "
                        "Gerar o Excel assim mesmo?", default="no"):
            return
        fim = self.periodo.fim
        destino = ddt.pasta_do_dia(RAIZ_SAIDA, fim) / output_name(fim)
        pergunta = dc.pergunta_sobrescrever(destino)
        if pergunta and not messagebox.askyesno(titulo, pergunta, default="no"):
            return
        try:
            r = excel_do_dia.gerar(
                modelo=self.modelo, destino=destino, data=fim, mapping=self.mapping,
                planilha=self.cfg.planilha,
                saldos={ln.linha: ln.saldo_do_dia for ln in self.saldos},
                a_pagar=pg.totais_para_o_painel(self.pagamentos),
                regras=self.regras, definidos=self.aportes.definidos_validos,
                a_mao=dc.movimentos_validos(self.dia.a_mao, self._rotulos_do_painel),
                distribuicoes=dc.distribuicoes_validas(self.dia.distribuicoes,
                                                       self._rotulos_do_painel),
                leitura_interrompida=self.leitura.interrompida)
        except (WorkbookError, OSError) as e:
            aberto = recados.excel_aberto(e, destino)   # "[Errno 13]" no .xlsx do dia: aberto no Excel
            self._log(f"\nO EXCEL DO DIA NÃO FOI GERADO\n{aberto or e}")
            messagebox.showwarning(titulo, f"Não gerei o Excel do dia.\n\n{aberto}" if aberto
                                   else widgets.recado_de_erro(e, "Não gerei o Excel do dia."))
            return
        except Exception as e:                              # noqa: BLE001
            # Como os outros geradores: erro inesperado vira recado, nunca a
            # exceção crua no callback do Tk (a pessoa acharia que gerou).
            self._log(f"\nO EXCEL DO DIA NÃO FOI GERADO\n[!] {e!r}")
            messagebox.showwarning(titulo, widgets.recado_de_erro(e, "Não gerei o Excel do dia."))
            return
        self.ultimo_arquivo = r.path
        self.b_pasta.configure(state="normal")
        self._log(f"\nExcel do dia: {str(r.path).replace(chr(92), '/')} "
                  f"({r.celulas_conferidas} células conferidas)")
        widgets.registrar_atividade("dia", "Excel do dia", "ok", r.path.name)
        self._abrir(r.path)

    def _gerar_planilha(self):
        if not self._pode_gerar("Planilha por conta"):
            return
        ini, fim = self.leitura.periodo
        nome = f"pagamentos_{ini:%Y-%m-%d}{'' if ini == fim else f'_a_{fim:%Y-%m-%d}'}.xlsx"
        try:
            arquivo = relatorio.gerar_excel(self._resultado_que_sai(),
                                            self._pasta_pagamentos() / nome, log=self._log)
        except Exception as e:                              # noqa: BLE001
            self._log(f"[!] planilha por conta: {e}")
            messagebox.showwarning("Planilha por conta",
                                   widgets.recado_de_erro(e, "Não gerei a planilha."))
            return
        self._log(f"Planilha por conta: {str(arquivo).replace(chr(92), '/')}")
        self._abrir(arquivo)

    def _gerar_html(self):
        if not self._pode_gerar("HTML dos pagamentos"):
            return
        # Sem o arquivo do dia, as transferências e os aportes gravados nele
        # não saem na lista de pagar, e a falta se leria como "não há".
        if self._dia_bloqueado and not messagebox.askyesno(
                "HTML dos pagamentos", f"{self._dia_bloqueado}\n\nOs aportes, transferências e "
                "distribuições gravados nesse arquivo NÃO vão sair no HTML. Gerar assim mesmo?",
                default="no"):
            return
        resultado = self._resultado_que_sai()
        # A pessoa física sai no HTML por `lancamentos`, sem passar pela tela:
        # nem o adiantado (é só da PJ) nem o já agendado podem ir por ali.
        fora = set(self.leitura.adiantados) | self._ids_que_nao_saem()
        lancamentos, aviso_pf = html_pagamentos.sem_os_segurados(self.leitura.lancamentos, fora)
        if aviso_pf:
            self._log(aviso_pf)
        # A escolha é a caixa do cartão 2: o `resultado` já vem sem os
        # reembolsos; aqui sai só a parte da pessoa física, que não passa
        # pela tela.
        if self._pessoas_reembolso and not self.var_reembolso.get():
            resultado, lancamentos, tirados = html_pagamentos.tirar_reembolsos(
                resultado, lancamentos, self._pessoas_reembolso, self.leitura.overviews,
                incluidos=self._reembolsos_incluidos, so_pessoa_fisica=True)
            for linha in self._sem_reembolsos()[1]:
                self._log(f"  - fora do HTML: {linha}")
            for linha in tirados:
                self._log(f"  - fora do HTML (pessoa física): {linha}")
        ini, fim = self.leitura.periodo
        pasta = self._pasta_pagamentos()
        # Os movimentos do dia (os da aba Regras e os à mão, os mesmos que a
        # tela soma) vão como pagamento da conta que manda, com a chave do
        # `pix_contas.json`, ou como pedido de aporte (dono, 03/12/2026).
        rotulos = self._rotulos_do_painel
        movimentos = dc.movimentos_do_dia(
            dc.movimentos_validos(self.dia.a_mao, rotulos) if self.dia else (),
            dc.distribuicoes_validas(self.dia.distribuicoes, rotulos) if self.dia else (),
            definidos=self.aportes.definidos_validos if self.aportes else None,
            regras=self.regras, rotulos=rotulos,
            entidades=getattr(self.aba_aportes, "entidades", None) or {})
        try:
            cadastro, aviso = pix_contas.carregar()
            if aviso and movimentos:
                self._log(f"[!] {aviso}")
            # Os rótulos entram também: a conta que manda e não tem pagamento
            # no dia ganha bloco com o nome do painel.
            no_painel = set(rotulos)
            primeiras = dc.contas_que_aportam(
                movimentos, list(dict.fromkeys([*resultado.contas, *rotulos])),
                lambda c: c if c in no_painel else self._rotulo_do_painel(c))
            gerados = html_pagamentos.gravar(resultado, lancamentos, self.leitura.anexos,
                                             pasta, ini, fim, pastas_extras=(pasta, util.pasta_base()),
                                             movimentos=movimentos, primeiras=primeiras,
                                             rotulo_de=self._rotulo_que_cobre, rotulos=rotulos,
                                             cadastro=cadastro)
        except Exception as e:                              # noqa: BLE001
            self._log(f"[!] HTML dos pagamentos: {e}")
            messagebox.showwarning("HTML dos pagamentos",
                                   widgets.recado_de_erro(e, "Não gerei o HTML."))
            return
        for linha in gerados.registro():
            self._log(linha)
        self._abrir(gerados.geral)

    def _ir_para_remessa(self):
        if self.aba_remessa is None or not self._pode_gerar("Remessa do Sicoob"):
            return
        if not self.abrir_remessa():
            self._log("[!] a aba Remessa/Retorno não está disponível para quem entrou.")
            return
        resultado = self._resultado_que_sai()
        for r in (r for regs in resultado.contas.values() for r in regs if r.get("a_mao")):
            self._log(f"  à mão não vai na remessa — pague pelo HTML: "
                      f"{r['favorecido']} {brl(de_float(r['valor']))}")
        self.aba_remessa.receber_apuracao(self.leitura, pg.ids_que_nao_saem(self.leitura.grupos),
                                          resultado=geracao.para_a_remessa(resultado),
                                          fora_ao_reapurar=set(self.leitura.adiantados)
                                          | self._ids_que_nao_saem())

    # --------------------------------------------------- aba Aportes
    def _dividir_de_fora(self):
        """(Envio dos sócios ou None, pares da aba Regras em dobro); (False,
        set()) = o dono cancelou a janela. Sem sócios conhecidos (Controle de
        aportes não lido), o aporte de fora fica como antes — não vai — e o
        Registro diz por quê."""
        mae = self.aportes.mae
        nas, outras = ads.movimentos_de_fora(self.dia.a_mao,
                                             ads.contas_da_mae(self.regras, mae),
                                             self._rotulos_do_painel)
        for destino, valor in outras:
            self._log(f"  - aporte de fora em {destino} ({brl(valor)}): não é da "
                      "conta-mãe — lance na aba Aportes à mão")
        enviados = dict(self.dia.enviados_aportes)
        a_dividir = {d: v for d, v in nas.items() if not ads.ja_mandado(enviados, d)}
        for destino, valor in nas.items():
            if destino not in a_dividir:
                quem = ", ".join(ads.socios_ja_mandados(enviados, destino))
                self._log(f"  [!] aporte de fora em {destino} ({brl(valor)}): já mandado "
                          f"hoje ({quem}) — confira a aba Aportes; não vai de novo")
        if not a_dividir:
            return None, set()
        entidades = self.aba_aportes.entidades
        socios, recado = ads.socios_da_mae(self._apuracoes, mae, entidades)
        if recado:
            self._log(f"\n[!] o aporte de fora NÃO foi para a aba Aportes: {recado}")
            return None, set()
        data = dc.data_das_operacoes(self.periodo)
        na_aba = list(self.aba_aportes.operacoes)
        avisos = ads.avisos_dos_socios(self._apuracoes, mae, entidades)
        for destino in a_dividir:
            for resumo in ads.ja_na_aba(na_aba, para_aportes.nome_no_cadastro(
                    destino, entidades), data):
                avisos.append(f"já está na aba Aportes hoje: {resumo} — se é este mesmo "
                              "aporte, cancele")
        divisoes = janelas.pedir_divisao(
            self, list(a_dividir.items()), socios, avisos,
            dividir=lambda v: ads.divisao_inicial(v, socios), ler=ads.ler_parte,
            validar=ads.validar_divisao)
        if divisoes is None:
            return False, set()
        return ads.operacoes(divisoes, a_dividir, entidades, self.aba_aportes.subcontas,
                             data, enviados=enviados,
                             definidos=self.aportes.definidos_validos,
                             sem_saldo=dc.contas_sem_saldo(self.saldos),
                             na_aba_aportes=na_aba)

    def _mandar_aportes(self):
        titulo = "Aportes"
        if self.aba_aportes is None or self.aportes is None or self._ocupado(titulo):
            return
        if self._dia_bloqueado:
            # Sem o arquivo do dia, não se sabe o que já foi mandado hoje: mandar
            # agora pode ser o segundo aporte (o ERP somaria os dois).
            messagebox.showwarning(titulo, f"{self._dia_bloqueado}\n\nÉ no arquivo do dia "
                                           "que fica o que já foi mandado hoje. Confira a "
                                           "aba Aportes e o arquivo (veja o Registro) "
                                           "antes de mandar.")
            return
        agora = dc.pergunta_saldo_de_agora(self.periodo,
                                           self._lido_no_dia or datetime.date.today(),
                                           acao="Mandar")
        if agora and not messagebox.askyesno(titulo, agora, default="no"):
            return
        # O aporte de fora na conta-mãe vai dividido entre os sócios (dono,
        # 29/10/2026). Cancelar a janela: NADA vai, nem o resto do clique.
        dos_socios, em_dobro = self._dividir_de_fora()
        if dos_socios is False:
            self._log("\nNada foi para a aba Aportes: a divisão do aporte de fora foi "
                      "cancelada.")
            return
        envio = para_aportes.operacoes(
            self.aportes.definidos_validos, self.regras, self.aba_aportes.entidades,
            self.aba_aportes.subcontas, dc.data_das_operacoes(self.periodo),
            enviados=dict(self.dia.enviados_aportes),
            sem_saldo=dc.contas_sem_saldo(self.saldos),
            na_aba_aportes=list(self.aba_aportes.operacoes),
            distribuicoes=dc.distribuicoes_validas(self.dia.distribuicoes,
                                                   self._rotulos_do_painel),
            contas_do_painel=self._rotulos_do_painel, pares_em_dobro=em_dobro)
        if dos_socios is not None:
            ads.juntar(envio, dos_socios)
        # Pendência NÃO foi (bloqueia); aviso foi, mas pede conferência. "Já
        # mandado" se resolve na aba Aportes: mandar de novo daqui seria um
        # segundo aporte por cima do primeiro.
        pendentes, avisos = dc.linhas_do_envio(envio)
        if pendentes:
            self._log("\nNÃO foram para a aba Aportes:")
            for linha in pendentes:
                self._log(f"  [!] {linha}")
        if avisos:
            self._log("\nForam, mas confira:")
            for linha in avisos:
                self._log(f"  [!] {linha}")
        informativos = dc.linhas_informativas(envio)
        if informativos:
            self._log("\nNão vão para a aba Aportes (está certo assim):")
            for linha in informativos:
                self._log(f"  - {linha}")
        mandar_sem_saldo = True
        if envio.sem_saldo:
            mandar_sem_saldo = messagebox.askyesno(
                titulo, f"{len(envio.sem_saldo)} operação(ões) envolvem conta sem saldo do "
                        "sistema — o mínimo dela não foi calculado.\n\n"
                        "Mandar assim mesmo?", default="no")
        mandadas, seguradas = dc.separar_envio(envio, mandar_sem_saldo)
        for op in seguradas:
            self._log(f"  segurada (conta sem saldo): {op.resumo()}")
        if not mandadas:
            messagebox.showinfo(titulo, (
                "Nada a mandar: só transferência entre contas (lance no banco; não é "
                "aporte)." if informativos and not pendentes and not seguradas
                else "Nada foi para a aba Aportes — veja o Registro."))
            return
        # O registro do que foi mandado é gravado ANTES de entregar: gravação
        # que falha não manda nada. Ao contrário (mandar e depois não conseguir
        # anotar), o próximo Buscar esqueceria o envio e o aporte iria em dobro.
        antes = dict(self.dia.enviados_aportes)
        self.dia.enviados_aportes = para_aportes.enviados_apos(antes, envio, mandadas, [])
        if not self._gravar_dia():
            self.dia.enviados_aportes = antes
            self._dia_bloqueado = self._dia_bloqueado or (
                "não consegui gravar o arquivo do dia (veja o Registro)")
            self._log("\nNADA foi para a aba Aportes: o registro do que é mandado não "
                      "foi gravado.")
            messagebox.showerror(titulo, "Não consegui gravar o arquivo do dia, onde fica o "
                                         "registro do que foi mandado — por isso NADA foi "
                                         "para a aba Aportes. Veja o Registro.")
            return
        recusas = self.aba_aportes.receber_operacoes(mandadas)
        recusadas = para_aportes.operacoes_recusadas(mandadas, recusas)
        for (_i, motivo), op in zip(recusas, recusadas):
            self._log(f"  [!] a aba Aportes recusou {op.resumo()}: {motivo}")
        if recusadas:
            # As recusadas não estão na aba: desmarcá-las. Se esta segunda
            # gravação falhar, o arquivo fica com elas como mandadas — o lado
            # seguro (seguram um envio, nunca liberam um segundo).
            self.dia.enviados_aportes = para_aportes.enviados_apos(antes, envio, mandadas,
                                                                   recusadas)
            if not self._gravar_dia():
                self._dia_bloqueado = self._dia_bloqueado or (
                    "não consegui gravar o arquivo do dia (veja o Registro)")
                messagebox.showerror(titulo, "O registro do que foi mandado NÃO foi salvo "
                                             "— não mande de novo antes de conferir a aba "
                                             "Aportes.")
        aceitas = len(mandadas) - len(recusadas)
        self._log(f"\n{aceitas} operação(ões) na lista da aba Aportes — confira lá e "
                  "clique em Lançar no Mais Controle.")
        if aceitas:
            self.abrir_aportes()
