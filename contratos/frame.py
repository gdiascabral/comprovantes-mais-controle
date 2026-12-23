# -*- coding: utf-8 -*-
"""Aba "Contratos de Venda" (grupo MENSAL).

Dois passos, como Pagamentos do Dia e Extratos Sicoob:

  1. Buscar   — lê o ERP e mostra a lista: obra, casa, comprador, o que
                recebeu no mês, empresa de destino e o contrato encontrado
                (ou o motivo).
  2. Arquivar — baixa, confere o conteúdo e grava só o que passou.

O passo separado existe porque quem confere quer VER antes de gravar — e é no
passo 1 que um erro do mapa cliente→empresa aparece, antes de qualquer arquivo
ir para a pasta errada. Cada rodada também custa uma sessão do ERP, que só
aceita uma por usuário.

Compartilha o navegador e a thread do AnexarFrame, como as outras cinco abas
do mesmo ERP.
"""
from __future__ import annotations

import datetime
import os
import queue
import tempfile
import time
import tkinter as tk
from pathlib import Path
from threading import Event
from tkinter import messagebox, ttk

import util
import widgets

#: A medida de layout que segue a fonte. `px(14)` são "os 14 px de quem
#: desenhou esta tela a 100%", ditos na escala de hoje — a 150% saem 21, e
#: a 100% saem os mesmos 14. Ver o bloco do `px` no `widgets.py`.
px = widgets.px

from . import conferencia as conf
from . import leitura
from . import pipeline
from . import resolver
from .destino import limpar as _limpar_nome

_fmt_dur = util.fmt_dur

#: Rótulo de TELA. A tabela que vira nome de pasta é a `util.MESES_PASTA`,
#: e quem guarda a forma de exibição é o `widgets`, par visual do `util`.
MESES = list(widgets.MESES)

#: O ☑/☐ da primeira coluna. Texto, e não imagem: o Treeview do ttk não tem
#: caixa de marcação, e desenhar uma custaria mais do que vale.
_MARCA = {True: "☑", False: "☐"}


def _sicoob():
    """O pacote do Sicoob, importado tarde.

    A árvore do fechamento (raiz, nome do mês, pasta da empresa) e o cadastro
    das empresas já moram lá; duplicar aqui seria criar um segundo mapa — e
    julho de 2026 já ficou partido uma vez por causa de dois mapas
    discordando. O import é tardio para esta aba montar mesmo se o pacote do
    Sicoob não estiver no caminho."""
    from extratos_sicoob import sicoob_config as cfg
    from extratos_sicoob import sicoob_contas as contas
    return cfg, contas


def _condicoes_curtas(imovel) -> str:
    """"Sinal, Entrada, 1ª FINANCIAMENTO" -> "Sinal, Entrada, Financiamento"."""
    curtas = []
    for c in imovel.condicoes:
        c = c.strip()
        c = c[2:].strip() if c[:2] in ("1ª", "1º") else c
        # FINANCIAMENTO -> Financiamento; FGTS fica FGTS (sigla).
        curtas.append(c.title() if c.isupper() and len(c) > 4 else c)
    return ", ".join(curtas)


class ContratosFrame(ttk.Frame):
    def __init__(self, master, anexar_frame):
        super().__init__(master)
        self.anx = anexar_frame          # dono do navegador e da thread
        self.q = queue.Queue()
        self.worker = None
        self._parar = Event()
        self.achados: list = []
        self.ultima_pasta: Path | None = None
        #: {(obra, unidade): nome do arquivo} — o que foi escolhido à mão nesta
        #: sessão, para uma nova busca não fazer perguntar tudo de novo.
        self.escolhas: dict = {}
        #: {chave_da_casa: distrato} — a marca DISTRATO mudada à mão nesta
        #: sessão. A busca refeita volta à sugestão do texto; sem isto, a
        #: correção da pessoa sumiria sem aviso.
        self.marcas_distrato: dict = {}
        self.janela = None               # a de resolver, quando está aberta

        cfg, _ = _sicoob()
        hoje = datetime.date.today()
        ano, mes = cfg.mes_anterior(hoje.year, hoje.month)
        self.v_mes = tk.StringVar(value=MESES[mes - 1])
        self.v_ano = tk.StringVar(value=str(ano))

        self._montar()
        try:                             # já nasce na cor do tema (sem flash)
            self.aplicar_cores(util.cor_escura(
                ttk.Style().lookup("TFrame", "background")))
        except Exception:
            pass
        self.after(150, self._drain)

    # ---------------------------------------------------------------- layout
    def _montar(self):
        PADX = px(widgets.PADX)
        self.cab = widgets.Cabecalho(
            self, "Contratos de Venda",
            "Acha o contrato de compra e venda das casas que receberam no "
            "mês, confere o conteúdo e arquiva na pasta da empresa.",
            trilha="Mensal  ›  Contratos")
        self.cab.pack(fill="x", padx=PADX, pady=px((16, 12)))
        # O meio da tela rola quando não cabe (ver `widgets.AreaRolavel`).
        corpo = widgets.AreaRolavel(self)
        self.b1 = widgets.Botao(self.cab.acoes, "Buscar", papel="passo",
                                command=self.buscar)
        self.b1.pack(side="left", padx=px((0, 8)))
        self.b2 = widgets.Botao(self.cab.acoes, "Conferir e arquivar",
                                papel="acao", command=self.arquivar,
                                state="disabled")
        self.b2.pack(side="left")

        # Os cartões é que passam a ser numerados; os botões dizem o verbo.
        f1 = widgets.Cartao(corpo, "Mês", 1)
        f1.pack(fill="x", padx=PADX, pady=px((0, 12)))
        linha = ttk.Frame(f1)
        linha.pack(fill="x")
        widgets.Campo(linha, "Mês", lambda p: ttk.Combobox(
            p, textvariable=self.v_mes, values=MESES, state="readonly",
            width=12)).pack(side="left", padx=px((0, 16)))
        anos = [str(a) for a in range(datetime.date.today().year + 1, 2019, -1)]
        widgets.Campo(linha, "Ano", lambda p: ttk.Combobox(
            p, textvariable=self.v_ano, values=anos, state="readonly",
            width=7)).pack(side="left", padx=px((0, 16)))
        ttk.Label(linha, style="Tenue.TLabel",
                  text="data do RECEBIMENTO (sinal, entrada, financiamento, "
                       "intermediação...)"
                  ).pack(side="left", pady=px((15, 0)))

        f2 = widgets.Cartao(
            corpo, "Casas que receberam no mês — marque as que entram", 2,
            padding=(16, 14))
        f2.pack(fill="both", expand=True, padx=PADX, pady=px((0, 12)))
        ttk.Label(f2, style="Tenue.TLabel", wraplength=px(900), justify="left",
                  text="Casa com distrato aparece com um contrato por "
                       "comprador; marque DISTRATO no que foi distratado — "
                       "ele é salvo com (Distratado) no nome."
                  ).pack(fill="x", pady=px((0, 8)))
        grade = ttk.Frame(f2); grade.pack(fill="both", expand=True)
        colunas = ("marca", "distrato", "obra", "casa", "comprador", "recebido",
                   "condicoes", "empresa", "situacao")
        self.tabela = ttk.Treeview(grade, columns=colunas, show="headings",
                                   height=9)
        for col, titulo, larg, ancora in (
                ("marca", "✔", 34, "center"),
                ("distrato", "DISTRATO", 70, "center"), ("obra", "OBRA", 170, "w"),
                ("casa", "CASA/UN", 62, "w"),
                ("comprador", "COMPRADOR", 190, "w"),
                ("recebido", "RECEBIDO NO MÊS", 110, "e"),
                ("condicoes", "CONDIÇÕES", 130, "w"),
                ("empresa", "EMPRESA", 115, "w"),
                ("situacao", "CONTRATO / MOTIVO", 280, "w")):
            self.tabela.heading(col, text=titulo)
            self.tabela.column(col, width=larg, anchor=ancora,
                               stretch=col not in ("marca", "distrato"))
        widgets.estilo_tabela(self.tabela)
        self.tabela.pack(fill="both", expand=True, side="left")
        ttk.Scrollbar(grade, orient="vertical", command=self.tabela.yview
                      ).pack(side="right", fill="y")
        # Duas maneiras de alternar, porque nenhuma é óbvia sozinha: clicar no
        # ☑ é o que a pessoa tenta primeiro, e o Espaço é o que sobra quando a
        # linha já está selecionada.
        self.tabela.bind("<Button-1>", self._clique_na_tabela)
        self.tabela.bind("<space>", lambda _e: self._alternar_selecionada())
        self.tabela.bind("<Double-1>", self._duplo_clique)

        pe = widgets.RodapeTabela(f2)
        pe.pack(fill="x", pady=px((10, 0)))
        self.lbl_marcadas = pe.resumo
        pe.link("Marcar todas", lambda: self._marcar_todas(True))
        pe.link("Desmarcar todas", lambda: self._marcar_todas(False))
        self.b_resolver = pe.link("Resolver esta casa…", self._resolver)
        self.b_resolver.configure(state="disabled")
        self.tabela.bind("<<TreeviewSelect>>", lambda _e: self._atualizar_resolver())

        # ---- barra de execução, acima do registro
        acao = ttk.Frame(self, style="Fundo.TFrame")
        acao.pack(fill="x", padx=PADX, pady=px((0, 10)))
        btns = ttk.Frame(acao, style="Fundo.TFrame")
        btns.pack(side="right", padx=px((16, 0)))
        self.b_stop = widgets.Botao(btns, "⏹  Parar", papel="perigo",
                                    command=self._parar_click, state="disabled")
        self.b_stop.pack(side="left")
        self.b_abrir = widgets.Botao(btns, "📂  Abrir pasta", papel="neutro",
                                     command=self._abrir_pasta,
                                     state="disabled")
        self.b_abrir.pack(side="left", padx=px((8, 0)))
        self.barra_exec = widgets.BarraExecucao(acao)
        self.barra_exec.pack(side="left", fill="x", expand=True)
        self.lbl = self.barra_exec.lbl
        self.pb = self.barra_exec.pb

        self.reg = widgets.Cartao(self, "Registro", padding=(12, 10))
        self.reg.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self.log = tk.Text(self.reg, wrap="word", relief="flat", borderwidth=0,
                           highlightthickness=0)
        self.log.pack(fill="both", expand=True)
        widgets.estilo_log(self.log)
        widgets.registro_elastico(self.reg, self.log)
        corpo.encaixar(acao, self.reg)

    def aplicar_cores(self, escuro: bool):
        try:
            widgets.estilo_log(self.log, escuro)
        except tk.TclError:
            pass

    # ------------------------------------------------------------- bomba de UI
    def _log(self, msg=""):
        """Pode ser chamado de QUALQUER thread: só enfileira."""
        self.q.put(("log", str(msg)))

    def _drain(self):
        try:
            while True:
                tipo, val = self.q.get_nowait()
                if tipo == "log":
                    self.log.insert("end", val + "\n"); self.log.see("end")
                elif tipo == "status":
                    self.lbl.config(text=val)
                elif tipo == "max":
                    self._total = max(val, 1)
                    self.pb.config(maximum=self._total, value=0)
                elif tipo == "prog":
                    self.barra_exec.progresso(val, getattr(self, "_total", 1))
                elif tipo == "lista":
                    self._mostrar(val)
                elif tipo == "botoes":
                    normal, tem_lista = val
                    self.b1.config(state="normal" if normal else "disabled")
                    self.b2.config(state="normal" if (normal and tem_lista)
                                   else "disabled")
                    self.b_stop.config(state="disabled" if normal else "normal")
                elif tipo == "pasta":
                    self.ultima_pasta = val
                    self.b_abrir.config(state="normal" if val else "disabled")
                elif tipo == "atividade":
                    estado, detalhe = val
                    widgets.registrar_atividade(
                        "ctr", "Arquivar contratos", estado, detalhe[:120])
                elif tipo == "resolver":
                    # Recado do download que roda na thread do navegador. Vai
                    # para a janela se ela ainda estiver aberta; senão, para o
                    # registro, que é onde a pessoa vai procurar depois.
                    aberta = False
                    try:
                        aberta = (self.janela is not None
                                  and self.janela.winfo_exists())
                    except tk.TclError:
                        aberta = False
                    if aberta:
                        self.janela.dizer(val)
                    else:
                        self.log.insert("end", val + "\n"); self.log.see("end")
        except queue.Empty:
            pass
        except Exception:
            pass                     # a bomba de UI nunca pode morrer
        finally:
            self.after(150, self._drain)

    def _mostrar(self, achados):
        self.tabela.delete(*self.tabela.get_children())
        for n, a in enumerate(achados):
            i = a.imovel
            situacao = a.revisao or (a.contrato or "—")
            if a.arquivado:
                situacao = ("já estava: " if a.ja_existia else "arquivado: ") \
                    + Path(a.destino).name
            # A cor da linha vem da SITUAÇÃO, pelo mesmo de-para que as
            # outras tabelas usam: arquivado é verde, "precisa de revisão" é
            # âmbar, sem contrato é vermelho.
            estado = ("ok" if a.arquivado else
                      "atencao" if a.revisao else
                      "info" if a.contrato else "erro")
            self.tabela.insert(
                "", "end", iid=str(n),
                values=(_MARCA[a.marcado],
                        _MARCA[a.distrato] if a.anexo else "",
                        i.obra or "—", i.rotulo,
                        (a.comprador_contrato or i.comprador or i.descricao)
                        + ("  (outro contrato da casa)"
                           if a.outro_contrato else ""),
                        f"{i.recebido:,.2f}", _condicoes_curtas(i),
                        a.empresa or "—",
                        f"{widgets.MARCAS_ESTADO[estado]}  {situacao}"),
                tags=widgets.linha_zebrada(n, estado))
        self._contar()
        self._atualizar_resolver()

    # ------------------------------------------------------------- marcação
    def _achado(self, iid: str):
        """O achado daquela linha. O iid É a posição na lista."""
        try:
            return self.achados[int(iid)]
        except (ValueError, IndexError):
            return None

    def _contar(self):
        marcadas = sum(1 for a in self.achados if a.marcado)
        fora = len(self.achados) - marcadas
        self.lbl_marcadas.config(
            text=(f"{marcadas} de {len(self.achados)} marcada(s)"
                  + (f"  ·  {fora} ficam de fora" if fora else ""))
            if self.achados else "")

    def _alternar(self, iid: str):
        a = self._achado(iid)
        if a is None:
            return
        if not a.marcado and (a.revisao or not a.anexo):
            # Marcar não pode virar "grave assim mesmo": sem contrato não há o
            # que baixar, e sem empresa não há pasta de destino.
            self.lbl.config(text=f"Esta casa ainda não dá para arquivar — "
                                 f"{a.revisao or 'sem contrato escolhido'}.")
            return
        a.marcado = not a.marcado
        self.tabela.set(iid, "marca", _MARCA[a.marcado])
        self._contar()

    def _alternar_distrato(self, iid: str) -> None:
        """Inverte a marca DISTRATO da linha (é ela que põe o sufixo no nome).

        Linha sem contrato (as em revisão) não tem o que marcar: só avisa. Nem
        a já arquivada: o arquivo já está na pasta com o nome de antes, e a
        marca trocada aqui não o renomearia."""
        a = self._achado(iid)
        if a is None:
            return
        if a.arquivado:
            self.lbl.config(
                text="Este contrato já foi arquivado — para mudar o nome, "
                     "renomeie o arquivo na pasta.")
            return
        if not a.anexo:
            self.lbl.config(
                text="Esta linha não tem contrato para marcar como distrato.")
            return
        a.distrato = not a.distrato
        self.marcas_distrato[pipeline.chave_da_casa(a)] = a.distrato
        self.tabela.set(iid, "distrato", _MARCA[a.distrato])

    def _alternar_selecionada(self):
        for iid in self.tabela.selection():
            self._alternar(iid)

    def _marcar_todas(self, valor: bool):
        for n, a in enumerate(self.achados):
            if valor and (a.revisao or not a.anexo):
                continue                 # o que não dá para arquivar fica fora
            a.marcado = valor
            if self.tabela.exists(str(n)):
                self.tabela.set(str(n), "marca", _MARCA[a.marcado])
        self._contar()

    def _clique_na_tabela(self, ev):
        if self.tabela.identify_region(ev.x, ev.y) != "cell":
            return
        coluna = self.tabela.identify_column(ev.x)
        if coluna == "#1":
            self._alternar(self.tabela.identify_row(ev.y))
        elif coluna == "#2":
            self._alternar_distrato(self.tabela.identify_row(ev.y))

    def _duplo_clique(self, ev):
        if self.tabela.identify_column(ev.x) in ("#1", "#2"):
            return "break"               # dois cliques no ☑ é só alternar
        self._resolver()

    # -------------------------------------------------------------- resolver
    def _atualizar_resolver(self):
        a = self._achado((self.tabela.selection() or [""])[0])
        self.b_resolver.config(
            state="normal" if (a is not None and pipeline.pode_resolver(a)
                               and not a.arquivado) else "disabled")

    def _resolver(self):
        a = self._achado((self.tabela.selection() or [""])[0])
        if a is None:
            return
        if a.arquivado:
            messagebox.showinfo("Contratos", "Esta casa já foi arquivada.")
            return
        if not pipeline.pode_resolver(a):
            messagebox.showinfo(
                "Contratos",
                f"{a.revisao}\n\nIsso se resolve no Mais Controle (a obra no "
                "cadastro, ou a casa na descrição do recebimento), não aqui.")
            return
        try:
            _, contas = _sicoob()
            self._empresas = contas.carregar().empresas
            empresas = [e.nome for e in self._empresas]
        except Exception as e:
            messagebox.showerror(
                "Cadastro",
                widgets.recado_de_erro(e, "Não consegui ler as empresas."))
            return
        self.janela = resolver.JanelaResolver(
            self, a, empresas,
            abrir_anexo=lambda anexo: self._abrir_anexo(a, anexo),
            ao_confirmar=lambda anexo, empresa, gravar:
                self._confirmado(a, anexo, empresa, gravar))

    def _confirmado(self, achado, anexo, empresa, gravar):
        """O que a janela decidiu, aplicado à lista (e ao cadastro)."""
        if empresa and gravar and empresa != achado.empresa:
            try:
                # Na nuvem, e não só no `contas_sicoob.json`: o arquivo é
                # regravado a partir da tabela `cliente_erp` a cada abertura,
                # e a escolha gravada só nele sumia no dia seguinte.
                from nuvem import clientes_erp, sessao
                clientes_erp.gravar(sessao.token(), empresa,
                                    achado.cliente_erp)
                self._log(f'Cadastro: "{achado.cliente_erp}" agora é cliente '
                          f"de {empresa} (gravado na nuvem).")
            except Exception as e:
                # A escolha continua valendo para esta rodada: perder o
                # trabalho da pessoa porque a internet caiu (ou o banco
                # recusou) seria pior do que perguntar de novo no mês que vem.
                messagebox.showwarning(
                    "Não gravei no cadastro",
                    widgets.recado_de_erro(e, "Não gravei no cadastro.")
                    + "\n\nA escolha vale para esta rodada; no mês que vem a "
                      "pergunta volta.")
        falta = pipeline.aplicar_resolucao(
            achado, anexo=anexo, empresa_nome=empresa,
            empresas=getattr(self, "_empresas", None))
        if anexo is not None:
            self.escolhas[pipeline.chave_da_casa(achado)] = \
                (anexo.get("filename") or "").strip()
        self._mostrar(self.achados)
        self._log(f"  RESOLVIDO  {achado.resumo}\n             "
                  + (f"ainda falta: {falta}" if falta
                     else f"contrato: {achado.contrato} · {achado.empresa}"))

    def _abrir_anexo(self, achado, anexo):
        """Baixa e abre o anexo para a pessoa olhar antes de escolher."""
        if self.anx.avisar_se_ocupado("abrir o anexo", aba=self):
            return
        self.worker = self.anx.submeter("Contratos — abrir anexo",
                                        self._t_abrir, achado, dict(anexo),
                                        dona=self)

    # ---------------------------------------------------------------- ações
    def _periodo(self) -> tuple[int, int]:
        return int(self.v_ano.get()), MESES.index(self.v_mes.get()) + 1

    def _parar_click(self):
        self._parar.set()
        self._log("\n⏹ Parando… termino o contrato atual e paro.")
        self.b_stop.config(state="disabled")

    def _abrir_pasta(self):
        if not self.ultima_pasta:
            return
        try:
            os.startfile(str(self.ultima_pasta))
        except OSError as e:
            messagebox.showerror(
                "Erro", widgets.recado_de_erro(e, "Não consegui abrir a "
                                                  "pasta."))

    def buscar(self):
        if self.anx.avisar_se_ocupado("os Contratos", aba=self):
            return
        self._parar.clear()
        self.log.delete("1.0", "end")
        self.q.put(("botoes", (False, False)))
        self.worker = self.anx.submeter("Contratos — buscar", self._t_buscar,
                                        dona=self)

    def arquivar(self):
        if self.anx.avisar_se_ocupado("os Contratos", aba=self):
            return
        if not [a for a in self.achados if a.marcado and not a.revisao and a.anexo]:
            prontas = [a for a in self.achados if not a.revisao and a.anexo]
            messagebox.showinfo(
                "Contratos",
                "Nenhuma casa marcada para arquivar."
                if prontas else "Nada para arquivar nesta lista.")
            return
        self._parar.clear()
        self.q.put(("botoes", (False, True)))
        self.worker = self.anx.submeter("Contratos — arquivar",
                                        self._t_arquivar, dona=self)

    # -------------------------------------------------------------- threads
    def _t_buscar(self):
        comeco = time.time()
        try:
            cfg, contas = _sicoob()
            ano, mes = self._periodo()
            self.q.put(("status", "Entrando no Mais Controle..."))
            api = self.anx.garantir_sessao(self._log)
            if not api.capturar_credenciais(self._log):
                raise RuntimeError("Não capturei a lista de pagamentos — é dela "
                                   "que saem os cabeçalhos de autenticação.")
            # As obras e os anexos vivem no OUTRO back-end, com cabeçalho
            # próprio. Quem garante esse segundo acesso é o `pipeline`, que é
            # quem sabe que precisa dos dois; aqui só se avisa da espera.
            self.q.put(("status", "Preparando o acesso aos anexos..."))

            mapa = contas.carregar()
            for aviso in contas.validar(mapa):
                self._log(f"  [aviso do cadastro] {aviso}")

            self.q.put(("status", "Lendo os recebimentos do mês..."))
            self.achados = pipeline.levantar(
                api, ano, mes, mapa.empresas, self._log,
                cancelar=self._parar.is_set,
                abrir_pdf=lambda dados: leitura.abrir_pdf(dados, self._log))

            voltaram = pipeline.reaplicar(self.achados, self.escolhas, self._log)
            if voltaram:
                self._log(f"{voltaram} escolha(s) desta sessão reaplicadas.")
            # Depois das escolhas: trocar o contrato à mão não mexe na marca,
            # mas a marca só volta em linha que tem contrato.
            marcas = pipeline.reaplicar_distratos(self.achados,
                                                  self.marcas_distrato)
            if marcas:
                self._log(f"{marcas} marca(s) de distrato desta sessão "
                          "reaplicadas.")

            self.q.put(("lista", self.achados))
            prontos = [a for a in self.achados if not a.revisao and a.anexo]
            revisao = [a for a in self.achados if a.revisao]
            self._log("")
            self._log(f"{len(prontos)} contrato(s) prontos para arquivar, "
                      f"{len(revisao)} em revisão.")
            for a in revisao:
                self._log(f"  REVISÃO  {a.resumo}\n           {a.revisao}")
            if revisao:
                self._log("Dá para resolver na tela: selecione a casa e clique "
                          "em \"Resolver esta casa…\" (ou dê dois cliques nela).")
            self.q.put(("status", f"Busca concluída em "
                                  f"{_fmt_dur(time.time() - comeco)}."))
        except Exception as e:
            self._log(f"[!] {e}")
            self.q.put(("status", "A busca parou por um erro."))
        finally:
            self.q.put(("botoes", (True, bool(self.achados))))

    def _api_com_anexos(self):
        """A sessão do ERP com os DOIS cabeçalhos prontos. Thread do navegador.

        Entre a busca e o "Arquivar"/"Abrir" a aba do robô pode ter fechado
        por estar parada (`ABA_OCIOSA_SEG`, modo central): o `MCApi` novo
        nasce sem credencial nenhuma, e o download morria em "Credenciais de
        anexos ainda não capturadas". Com a sessão viva, as duas capturas
        devolvem na hora."""
        api = self.anx.garantir_sessao(self._log)
        if not api.capturar_credenciais(self._log):
            raise RuntimeError("Não capturei a lista de pagamentos — é dela "
                               "que saem os cabeçalhos de autenticação.")
        if not api.garantir_credenciais_anexos(self._log):
            raise RuntimeError("Não consegui o acesso aos anexos do Mais "
                               "Controle — rode de novo.")
        return api

    def _t_arquivar(self):
        comeco = time.time()
        try:
            cfg, contas = _sicoob()
            ano, mes = self._periodo()
            mapa = contas.carregar()
            raiz = mapa.raiz or cfg.RAIZ_PADRAO

            api = self._api_com_anexos()
            self._log("")
            self._log("Baixando e conferindo cada contrato "
                      "(contrato escaneado passa por OCR e demora mais)...")
            pipeline.arquivar(
                api, self.achados, Path(raiz), ano, mes,
                cfg.nome_do_mes, cfg.nome_pasta_empresa,
                abrir_pdf=lambda dados: leitura.abrir_pdf(dados, self._log),
                log=self._log,
                cancelar=self._parar.is_set,
                progresso=lambda i, n: (self.q.put(("max", n)),
                                        self.q.put(("prog", i))))

            self.q.put(("lista", self.achados))
            arquivados = [a for a in self.achados if a.arquivado]
            retidos = [a for a in self.achados if a.anexo and not a.arquivado]
            self._log("")
            self._log(f"{len(arquivados)} arquivado(s), {len(retidos)} retido(s).")
            caminho = self._resumo(ano, mes, raiz)
            if caminho:
                self._log(f"Resumo: {str(caminho).replace(chr(92), '/')}")
                self.q.put(("pasta", caminho.parent))
            self.q.put(("status", f"Concluído em "
                                  f"{_fmt_dur(time.time() - comeco)}."))
            parado = self._parar.is_set()
            estado = ("erro" if retidos and not arquivados else
                      "atencao" if retidos or parado else "ok")
            self.q.put(("atividade", (
                estado, f"{len(arquivados)} arquivado(s), {len(retidos)} retido(s)"
                + (" · interrompido" if parado else ""))))
        except Exception as e:
            self._log(f"[!] {e}")
            self.q.put(("status", "O arquivamento parou por um erro."))
            self.q.put(("atividade", ("erro", f"O arquivamento parou por um erro: {e}")))
        finally:
            self.q.put(("botoes", (True, bool(self.achados))))

    def _t_abrir(self, achado, anexo):
        """Baixa um anexo e abre no visualizador padrão. Thread do navegador.

        Antes de baixar, relista os anexos DAQUELA obra: o `downloadUrl` é URL
        pré-assinada do S3 com `Expires` curto, e a pessoa costuma abrir a
        janela bem depois da busca. Sem isto, "abrir para olhar" viraria "rode
        a busca de novo", que é justamente o que a janela existe para evitar."""
        nome = (anexo.get("filename") or "anexo").strip()
        try:
            api = self._api_com_anexos()
            atual = pipeline.anexo_atual(api, achado, anexo)
            dados = api.baixar_anexo(atual.get("downloadUrl"))
            if not dados:
                self.q.put(("resolver", f"não consegui baixar \"{nome}\"."))
                return
            # O id no nome: dois anexos de nome igual não disputam o arquivo.
            marca = str(anexo.get("id") or "")[:8]
            alvo = (Path(tempfile.gettempdir()) / "contratos-mais-controle"
                    / (_limpar_nome(f"{marca} {nome}".strip()) or "anexo.pdf"))
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_bytes(dados)
            os.startfile(str(alvo))
            self.q.put(("resolver", f"abri \"{nome}\" para conferir."))
        except Exception as e:
            self.q.put(("resolver", f"não deu para abrir \"{nome}\": {e}"))

    @staticmethod
    def _recebimentos_da_linha(achado) -> list:
        """Os recebimentos que a linha lista no resumo: os da casa, só na
        linha do recebimento (a extra é o contrato de outra pessoa)."""
        return [] if achado.outro_contrato else achado.imovel.recebimentos

    def _resumo(self, ano: int, mes: int, raiz) -> Path | None:
        """Grava o resumo do mês ao lado dos contratos.

        Texto, e não PDF: o que se precisa daqui é conferir o que entrou e o
        que ficou de fora, e um .txt abre em qualquer lugar, sobrevive a
        navegador fechado e não depende do CDP. Cada casa sai com os seus
        recebimentos, um a um — é sobre eles que o contábil apura.

        A linha extra de uma casa com distrato divide o `imovel` com a do
        recebimento: ela não conta como casa, não soma o dinheiro e não lista
        os recebimentos — senão o mês sairia com a casa e o valor em dobro."""
        cfg, _ = _sicoob()
        arquivados = [a for a in self.achados if a.arquivado]
        if not arquivados and not self.achados:
            return None
        try:
            pasta = (Path(raiz) / str(ano) / cfg.nome_do_mes(mes))
            pasta.mkdir(parents=True, exist_ok=True)
            alvo = pasta / f"CONTRATOS {ano}{mes:02d} - conferencia.txt"
            linhas = [f"Contratos de compra e venda — {cfg.nome_do_mes(mes)} {ano}",
                      "=" * 64, ""]
            casas = [a for a in self.achados if not a.outro_contrato]
            total = sum((a.imovel.recebido for a in casas),
                        start=type(self.achados[0].imovel.recebido)(0))
            n_receb = sum(len(a.imovel.recebimentos) for a in casas)
            linhas.append(f"{len(casas)} casa(s) com {n_receb} "
                          f"recebimento(s) no mês, somando R$ {total:,.2f}")
            linhas.append(f"{len(arquivados)} arquivado(s)")
            linhas.append("")
            for a in self.achados:
                if not a.arquivado:
                    continue
                rs = conf.ressalvas(a.resultado_conferencia)
                extra = f"   (não deu para conferir: {', '.join(rs)})" if rs else ""
                linhas.append(f"OK   {a.resumo}"
                              + ("  (Distratado)" if a.distrato else ""))
                linhas.append(f"     -> {Path(a.destino).name}{extra}")
                for r in self._recebimentos_da_linha(a):
                    linhas.append(f"        {r.data}  {r.condicao:<28} "
                                  f"R$ {r.valor:>14,.2f}")
                # Quem decidiu à mão fica registrado. Daqui a seis meses é a
                # diferença entre auditar e adivinhar.
                mao = [t for t, sim in (("contrato escolhido à mão",
                                         a.contrato_manual),
                                        ("empresa definida à mão",
                                         a.empresa_manual),
                                        ("já estava na pasta", a.ja_existia),
                                        ("lido por OCR", a.leitura == "OCR"))
                       if sim]
                if mao:
                    linhas.append(f"        ({'; '.join(mao)})")
            pendentes = [a for a in self.achados if not a.arquivado]
            if pendentes:
                linhas += ["", "PRECISAM DE REVISÃO", "-" * 64]
                for a in pendentes:
                    motivo = a.revisao or "não foi marcada para arquivar nesta rodada"
                    linhas.append(f"     {a.resumo}")
                    linhas.append(f"       {motivo}")
                    for r in self._recebimentos_da_linha(a):
                        linhas.append(f"        {r.data}  {r.condicao:<28} "
                                      f"R$ {r.valor:>14,.2f}")
            alvo.write_text("\n".join(linhas) + "\n", encoding="utf-8")
            return alvo
        except OSError:
            return None
