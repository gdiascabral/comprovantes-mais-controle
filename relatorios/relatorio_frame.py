# -*- coding: utf-8 -*-
"""
Aba "Relatório Mensal": baixa em PDF o extrato de cada conta bancária.

Compartilha o navegador e a thread do AnexarFrame — o Playwright síncrono só
aceita uma thread, e abrir um segundo Chrome significaria um segundo login.
É o mesmo arranjo da Conferência e dos Aportes.
"""
from __future__ import annotations

import calendar
import datetime
import os
import queue
import subprocess
import time
import tkinter as tk
from pathlib import Path
from threading import Event
from tkinter import messagebox, ttk


from . import conferir_mapas
from . import contas_mc
from . import extrato_mc

# Estes dois vivem em OUTRAS pastas de aba, e entram aqui em cima de
# propósito. Enquanto o import morava dentro do `try` do `_conferir_mapas`, o
# `except Exception: pass` engolia junto a falha de IMPORTAR: bastava a ordem
# do sys.path mudar, ou um arquivo faltar no codigo.zip, para a conferência que
# impede o mês partido sumir para sempre — sem uma linha em lugar nenhum. Aqui,
# se algum dia faltar, o app não abre e alguém fica sabendo no mesmo dia.
from extratos_sicoob import sicoob_config

from anexar import config

from nuvem import contas_central

import util

#: Duração e pasta-base vinham em cópias byte a byte por aba. Uma cópia de
#: regra de CAMINHO é como um app passa a procurar o mesmo arquivo em dois
#: lugares; uma de FORMATO é como a mesma duração aparece de dois jeitos.
_fmt_dur = util.fmt_dur
_pasta_base = util.pasta_base

import widgets

#: A medida de layout que segue a fonte. `px(14)` são "os 14 px de quem
#: desenhou esta tela a 100%", ditos na escala de hoje — a 150% saem 21, e
#: a 100% saem os mesmos 14. Ver o bloco do `px` no `widgets.py`.
px = widgets.px

CampoData = widgets.CampoData

#: Rótulo de TELA. A tabela que vira nome de pasta é a `util.MESES_PASTA`,
#: e quem guarda a forma de exibição é o `widgets`, par visual do `util`.
MESES = list(widgets.MESES)






class RelatorioFrame(ttk.Frame):
    _TEXTO_VAZIO = ('Ainda não há lista de contas. Clique em "Atualizar '
                    'contas", no rodapé do menu.')

    def __init__(self, master, anexar_frame):
        super().__init__(master)
        self.anx = anexar_frame          # dono do navegador e da thread
        self.q = queue.Queue()
        self.worker = None
        self._parar = Event()
        self.contas: list[dict] = []
        self.vars_contas: dict[str, tk.BooleanVar] = {}
        self.ultima_pasta: Path | None = None
        self.mapa: contas_mc.Mapa | None = None
        self._erro_mapa = ""             # último motivo (não repete no registro)
        self._assinatura = None          # ([(id, nome)], data do mapa) montados
        #: A data do contas_mc.json quando o mapa foi lido: arquivo mudado
        #: faz o `ao_abrir` reler o mapa e remontar a lista.
        self._data_mapa_lido = None
        self.sem_destino: set[str] = set()
        self.sem_banco: set[str] = set()

        hoje = datetime.date.today()
        anterior = hoje.replace(day=1) - datetime.timedelta(days=1)
        self.v_mes = tk.StringVar(value=MESES[anterior.month - 1])
        self.v_ano = tk.StringVar(value=str(anterior.year))
        self.v_personalizado = tk.BooleanVar(value=False)
        self.v_ini = tk.StringVar(value=f"{anterior.replace(day=1):%d/%m/%Y}")
        self.v_fim = tk.StringVar(value=f"{anterior:%d/%m/%Y}")
        self.v_pasta = tk.StringVar(value="(definido em contas_mc.json)")

        self._build()
        self.after(150, self._drain)

    # ---------------------------------------------------------------- layout
    def _build(self):
        PADX = px(widgets.PADX)

        self.cab = widgets.Cabecalho(
            self, "Relatório Mensal",
            "Baixa o extrato de cada conta bancária do período, com todos os "
            "lançamentos, num PDF por conta.",
            trilha="Mensal  ›  Relatório Mensal")
        self.cab.pack(fill="x", padx=PADX, pady=px((16, 12)))
        # O meio da tela rola quando não cabe (ver `widgets.AreaRolavel`).
        corpo = widgets.AreaRolavel(self)
        # Sem botão de passo 1: o Enter global não faz nada aqui, de propósito
        # (o b2 abre um lote longo no Chrome; Enter solto não pode iniciá-lo).
        self.b2 = widgets.Botao(self.cab.acoes, "Gerar os extratos",
                                papel="acao", command=self.gerar,
                                state="disabled")
        self.b2.pack(side="left")

        # Os cartões é que passam a ser numerados; os botões dizem o verbo.
        f1 = widgets.Cartao(corpo, "Período", 1)
        f1.pack(fill="x", padx=PADX, pady=px((0, 12)))

        linha = ttk.Frame(f1)
        linha.pack(fill="x")
        campo_mes = widgets.Campo(linha, "Mês", lambda p: ttk.Combobox(
            p, textvariable=self.v_mes, values=MESES, state="readonly",
            width=12))
        campo_mes.pack(side="left", padx=px((0, 16)))
        self.cb_mes = campo_mes.widget
        anos = [str(a) for a in range(datetime.date.today().year + 1, 2019, -1)]
        campo_ano = widgets.Campo(linha, "Ano", lambda p: ttk.Combobox(
            p, textvariable=self.v_ano, values=anos, state="readonly", width=7))
        campo_ano.pack(side="left", padx=px((0, 16)))
        self.cb_ano = campo_ano.widget
        self.lbl_periodo = ttk.Label(linha, style="Apoio.TLabel")
        self.lbl_periodo.pack(side="left", pady=px((15, 0)))

        pers = ttk.Frame(f1)
        pers.pack(fill="x", pady=px((12, 0)))
        ttk.Checkbutton(pers, text="Usar um intervalo de datas em vez do mês inteiro",
                        variable=self.v_personalizado,
                        command=self._alternar_periodo).pack(anchor="w")
        self.f_datas = ttk.Frame(f1)
        widgets.Campo(self.f_datas, "De", lambda p: CampoData(p, self.v_ini)
                      ).pack(side="left", padx=px((0, 16)))
        widgets.Campo(self.f_datas, "Até", lambda p: CampoData(p, self.v_fim)
                      ).pack(side="left")

        for var in (self.v_mes, self.v_ano):
            var.trace_add("write", lambda *_: self._atualizar_rotulo())
        self._atualizar_rotulo()

        # ---- card 2: contas
        self.f_contas = f2 = widgets.Cartao(
            corpo, "Contas bancárias — marque as desejadas", 2)
        f2.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self.rodape_contas = widgets.RodapeTabela(f2.acoes)
        self.rodape_contas.pack()

        # Lista rolável: são ~34 contas, com nomes longos. Antes de carregar
        # ela é uma frase só, e cresce em `_montar_contas`.
        self.canvas = tk.Canvas(f2, height=px(24), highlightthickness=0,
                                borderwidth=0)
        self.barra = barra = ttk.Scrollbar(f2, orient="vertical",
                                           command=self.canvas.yview)
        self.contas_box = ttk.Frame(self.canvas)
        self.contas_box.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.janela_lista = self.canvas.create_window((0, 0), window=self.contas_box,
                                                      anchor="nw")
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self.janela_lista, width=e.width))
        self.canvas.configure(yscrollcommand=barra.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        # A barra de rolagem só entra junto com a lista: numa faixa de 24 px
        # ela vira duas setinhas espremidas ao lado de uma frase.
        self.lbl_vazio = ttk.Label(
            self.contas_box, style="Tenue.TLabel",
            text=self._TEXTO_VAZIO)
        self.lbl_vazio.pack(anchor="w")

        # ---- card 3: destino
        # O destino não é mais escolhido à mão: cada conta tem o seu, definido
        # em contas_mc.json. O campo virou informação, não decisão.
        f3 = widgets.Cartao(corpo, "Onde salva", 3)
        f3.pack(fill="x", padx=PADX, pady=px((0, 12)))
        ttk.Entry(f3, textvariable=self.v_pasta, state="readonly"
                  ).pack(side="left", fill="x", expand=True)
        ttk.Label(f3, style="Tenue.TLabel",
                  text="  cada conta vai para a pasta da sua empresa"
                  ).pack(side="left")

        # ---- barra de execução, acima do registro
        acao = ttk.Frame(self, style="Fundo.TFrame")
        acao.pack(fill="x", padx=PADX, pady=px((0, 10)))
        btns = ttk.Frame(acao, style="Fundo.TFrame")
        btns.pack(side="right", padx=px((16, 0)))
        self.b_stop = widgets.Botao(btns, "⏹  Parar", papel="perigo",
                                    command=self._parar_click, state="disabled")
        self.b_stop.pack(side="left")
        self.b_abrir = widgets.Botao(btns, "📂  Abrir pasta", papel="neutro",
                                     command=self._abrir_pasta, state="disabled")
        self.b_abrir.pack(side="left", padx=px((8, 0)))
        self.barra_exec = widgets.BarraExecucao(acao)
        self.barra_exec.pack(side="left", fill="x", expand=True)
        self.lbl = self.barra_exec.lbl
        self.pb = self.barra_exec.pb

        # ---- registro
        self.reg = widgets.Cartao(self, "Registro", padding=(12, 10))
        self.reg.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self.log = tk.Text(self.reg, wrap="word", relief="flat", borderwidth=0,
                           highlightthickness=0)
        self.log.pack(fill="both", expand=True)
        widgets.estilo_log(self.log)
        widgets.registro_elastico(self.reg, self.log)
        corpo.encaixar(acao, self.reg)

    def _alternar_periodo(self):
        if self.v_personalizado.get():
            self.f_datas.pack(fill="x", pady=px((10, 0)))
        else:
            self.f_datas.pack_forget()
        self._atualizar_rotulo()

    def _atualizar_rotulo(self):
        try:
            ini, fim = self._periodo()
        except ValueError:
            self.lbl_periodo.configure(text="")
            return
        self.lbl_periodo.configure(text=f"→ {ini:%d/%m/%Y} a {fim:%d/%m/%Y}")

    def _periodo(self) -> tuple[datetime.date, datetime.date]:
        """Datas escolhidas. Levanta ValueError se o que foi digitado não serve."""
        if self.v_personalizado.get():
            ini = datetime.datetime.strptime(self.v_ini.get().strip(), "%d/%m/%Y").date()
            fim = datetime.datetime.strptime(self.v_fim.get().strip(), "%d/%m/%Y").date()
            if ini > fim:
                ini, fim = fim, ini
            return ini, fim
        mes = MESES.index(self.v_mes.get()) + 1
        ano = int(self.v_ano.get())
        return (datetime.date(ano, mes, 1),
                datetime.date(ano, mes, calendar.monthrange(ano, mes)[1]))

    # Os três abaixo são `staticmethod` porque não dependem de nada da tela: é
    # assim que a regra de NOME do arquivo — a que decide se este PDF
    # substitui o do mês fechado — pode ser exercitada sem abrir uma janela.
    @staticmethod
    def _mes_fechado(ini: datetime.date, fim: datetime.date) -> bool:
        """Do primeiro ao último dia do MESMO mês.

        É a única forma de período que pode usar o nome de arquivo do
        fechamento (`202607 ...`). Qualquer outra é recorte, e recorte que
        usasse aquele nome apagaria o extrato do mês inteiro."""
        return (ini.day == 1
                and fim.day == calendar.monthrange(fim.year, fim.month)[1]
                and (ini.year, ini.month) == (fim.year, fim.month))

    @staticmethod
    def _nome_do_periodo(ini: datetime.date, fim: datetime.date) -> str:
        """As duas datas do recorte: "01-07-2026 a 15-07-2026".

        É para ISSO que ela existe, e por isso vale mais que um detalhe de
        formatação: pedir 01/07 a 15/07 para tirar uma dúvida gravava por
        cima do extrato de julho já arquivado, porque o nome saía do mês do
        INÍCIO. A trava de paginação não pega — o extrato parcial está
        completo *para o período pedido*, então `conferir_antes_de_salvar`
        aprova, e nada no disco denuncia depois.

        Separador `-` e não `/`: isto vira nome de arquivo no Windows, onde a
        barra é separador de pasta. O resto (dígitos, espaços e o "a") é
        aceito em qualquer nome."""
        return f"{ini:%d-%m-%Y} a {fim:%d-%m-%Y}"

    @staticmethod
    def _periodo_no_nome(ini: datetime.date, fim: datetime.date) -> str:
        """O que `contas_mc.nome_arquivo` põe no lugar do `AAAAMM`.

        Vazio para mês fechado — aí o nome de sempre vale, e é ele que o
        fechamento arquiva junto do OFX do banco, na mesma pasta e com o
        mesmo começo."""
        if RelatorioFrame._mes_fechado(ini, fim):
            return ""
        return RelatorioFrame._nome_do_periodo(ini, fim)

    def _garantir_mapa(self) -> bool:
        """Carrega o mapa conta→pasta, avisando de forma legível quando falta."""
        if self.mapa is not None:
            return True
        try:
            self.mapa = contas_mc.carregar()
        except contas_mc.MapaInvalido as e:
            if str(e) != self._erro_mapa:    # ao_abrir repete a cada visita
                self._log(f"[!] {e}")
            self._erro_mapa = str(e)
            return False
        self._erro_mapa = ""
        self.v_pasta.set(str(self.mapa.raiz).replace("\\", "/"))
        self._conferir_mapas()
        return True

    def _conferir_mapas(self):
        """Avisa se o outro mapa manda alguma conta para pasta diferente.

        O PDF do Mais Controle e o OFX do Sicoob são da MESMA conta e do MESMO
        mês: têm de cair na mesma pasta. Quando os mapas divergem, cada aba
        cria a sua e o mês fica partido — sem nada no disco denunciando.

        Continua sem poder barrar a aba, mas não sem poder ser vista falhar:
        o `pass` de antes fazia "não achei divergência" e "não consegui
        conferir" ficarem idênticos para quem olha a tela."""
        try:
            n = conferir_mapas.avisar(contas_mc.ARQUIVO_MAPA,
                                      sicoob_config.ARQUIVO_CONTAS, self._log)
            if n:
                self._log("  Alinhe os dois arquivos antes de baixar, senão os "
                          "extratos deste mês vão para pastas diferentes.")
        except Exception as e:            # noqa: BLE001 — degrada, mas registra
            config.diag(f"Relatório Mensal: a conferência dos dois mapas não "
                        f"rodou ({e!r})")
            self._log("  [aviso] não consegui conferir os dois mapas de pasta "
                      "(o motivo ficou no diagnostico.log).")

    def _abrir_pasta(self):
        if self.ultima_pasta and self.ultima_pasta.exists():
            try:
                os.startfile(self.ultima_pasta)          # noqa: S606 (Windows)
            except Exception:
                subprocess.Popen(["explorer", str(self.ultima_pasta)])

    def _parar_click(self):
        self._parar.set()
        self.lbl.configure(text="Parando após a conta atual...")
        self.b_stop.configure(state="disabled")

    def aplicar_cores(self, escuro: bool):
        try:
            widgets.estilo_log(self.log, escuro)
            widgets.estilo_canvas(self.canvas)
        except tk.TclError:
            pass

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
                elif tipo == "progresso":
                    feitos, total = valor
                    self.barra_exec.progresso(feitos, total)
                elif tipo == "botoes":
                    self.b2.configure(
                        state="normal" if valor == "normal" and self.contas else "disabled")
                    self.b_stop.configure(
                        state="disabled" if valor == "normal" else "normal")
                elif tipo == "pasta_pronta":
                    self.ultima_pasta = valor
                    self.b_abrir.configure(state="normal")
        except queue.Empty:
            pass
        self.after(150, self._drain)

    # ------------------------------------------------------------- etapa 1
    def ao_abrir(self):
        """O app chama a cada vez que a aba aparece: só arquivo local, barato.

        A lista não sai mais do ERP por aqui (isso abria o Chrome só para
        listar): vem da busca central, que o menu "Atualizar contas" renova.
        Remonta só se a lista ou o contas_mc.json mudaram: a aba é reaberta a
        todo momento, e remontar à toa pisca e volta a lista ao topo."""
        self._atualizar_lista(forcar=False)

    def recarregar_contas(self):
        """O gancho da busca central ("Atualizar contas" e abertura).

        Relê o contas_mc.json e remonta SEMPRE (revisão final, 05/10/2026):
        conta incluída agora no mapa seguia "sem pasta no mapa" até reabrir o
        app, porque o mapa velho ficava guardado e, com a lista do ERP igual,
        a lista nem era remontada."""
        self._atualizar_lista(forcar=True)

    @staticmethod
    def _data_do_mapa():
        """Quando o contas_mc.json mudou pela última vez (None se não há)."""
        try:
            return contas_mc.ARQUIVO_MAPA.stat().st_mtime_ns
        except OSError:
            return None

    def _atualizar_lista(self, forcar: bool):
        if self.worker and not self.worker.done():
            return                    # lote rodando: a lista não troca no meio
        data_do_mapa = self._data_do_mapa()
        if forcar or data_do_mapa != self._data_mapa_lido:
            self.mapa = None          # o `_garantir_mapa` relê do arquivo
        if not self._garantir_mapa():
            self.q.put(("status", "Falta o mapa contas_mc.json."))
            self._mostrar_lista_vazia(
                self._erro_mapa or "Falta o mapa contas_mc.json.")
            self._assinatura = None
            self.contas = []
            return
        self._data_mapa_lido = data_do_mapa
        novas = contas_central.ler_lista()
        # A data do mapa entra na assinatura: pasta nova no contas_mc.json
        # muda o destino (e a marca) mesmo com a lista do ERP igual.
        assinatura = ([(c.get("id"), c["nome"]) for c in novas], data_do_mapa)
        if not forcar and assinatura == self._assinatura:
            return                    # nada mudou: não pisca nem volta ao topo
        self._assinatura = assinatura
        marcadas = {c["nome"] for c in self.contas
                    if self.vars_contas.get(c["id"]) is not None
                    and self.vars_contas[c["id"]].get()}
        antigas = {c["nome"] for c in self.contas}
        travadas_antes = {c["nome"] for c in self.contas
                          if c["id"] in self.sem_destino | self.sem_banco}
        self.contas = novas
        self._montar_contas(self.contas)
        travadas = self.sem_destino | self.sem_banco
        # Quem já estava marcado continua: a aba é reaberta a todo momento, e
        # perder a seleção a cada visita faria refazer o trabalho de marcar.
        # A exceção é a conta que estava desmarcada por falta de pasta ou de
        # banco no mapa e que o mapa novo resolveu: aquilo não foi escolha de
        # ninguém, e ela nasce marcada como qualquer outra.
        for c in self.contas:
            liberada = (c["nome"] in travadas_antes
                        and c["id"] not in travadas)
            if c["nome"] in antigas and not liberada:
                self.vars_contas[c["id"]].set(c["nome"] in marcadas)
        self._contar_contas()

    def _montar_contas(self, contas):
        if not contas:
            self._mostrar_lista_vazia()
            return
        self.canvas.configure(height=px(150))
        self.barra.pack(side="right", fill="y")
        widgets.cartao_elastico(self.f_contas, cheio=True)
        for w in self.contas_box.winfo_children():
            if w is not self.lbl_vazio:      # o aviso é reaproveitado
                w.destroy()
        self.lbl_vazio.pack_forget()
        self.vars_contas = {}
        self.sem_destino = set()
        self.sem_banco = set()
        for conta in contas:
            # A lista vem do ERP; o mapa só diz onde salvar. Conta que o mapa
            # não conhece nasce DESMARCADA e avisando — melhor não baixar do
            # que baixar sem saber o destino.
            #
            # Conta que o mapa conhece mas está SEM BANCO nasce desmarcada
            # pelo mesmo motivo: o banco é que nomeia o arquivo, e sem ele o
            # PDF sai "202607  MAIS CONTROLE.pdf", sem dizer de que banco é.
            # O mapa carrega assim de propósito (uma conta ruim não derruba as
            # outras); quem USA o banco é que barra a conta, e esta aba usa.
            destino = self.mapa.de(conta["nome"]) if self.mapa else None
            if destino is None:
                self.sem_destino.add(conta["id"])
            elif not destino.banco.strip():
                self.sem_banco.add(conta["id"])
            v = tk.BooleanVar(value=destino is not None
                              and bool(destino.banco.strip()))
            self.vars_contas[conta["id"]] = v
            if destino is None:
                rotulo = f'{conta["nome"]}   (sem pasta no mapa)'
            else:
                rotulo = (f'{conta["nome"]}   →   {destino.empresa} '
                          f'/ {destino.pasta}')
                if not destino.banco.strip():
                    rotulo += "   (sem banco no mapa)"
            ttk.Checkbutton(self.contas_box, text=rotulo, variable=v).pack(anchor="w")
        # "Marcar/Desmarcar todas" e a contagem sobem para o cabeçalho do
        # cartão: dentro da lista rolável eles saíam da tela justamente quando
        # havia contas demais para conferir uma a uma.
        self.rodape_contas.limpar_links()
        self.rodape_contas.link("Marcar todas", lambda: self._todas_contas(True))
        self.rodape_contas.link("Desmarcar todas",
                                lambda: self._todas_contas(False))
        for v in self.vars_contas.values():
            v.trace_add("write", lambda *_a: self._contar_contas())
        self._contar_contas()
        self.b2.configure(state="normal")

    def _mostrar_lista_vazia(self, motivo: str = ""):
        self.lbl_vazio.configure(text=motivo or self._TEXTO_VAZIO)
        for w in self.contas_box.winfo_children():
            if w is not self.lbl_vazio:
                w.destroy()
        self.vars_contas, self.sem_destino, self.sem_banco = {}, set(), set()
        self.lbl_vazio.pack(anchor="w")
        self.rodape_contas.limpar_links()
        self.rodape_contas.definir(texto="")
        self.b2.configure(state="disabled")

    def _todas_contas(self, marcar: bool):
        for v in self.vars_contas.values():
            v.set(marcar)

    def _contar_contas(self):
        try:
            marcadas = [c for c, v in self.vars_contas.items() if v.get()]
        except tk.TclError:
            return                       # aba fechando com o trace pendente
        fora = len(self.vars_contas) - len(marcadas)
        sem_mapa = len(self.sem_destino)
        sem_banco = len(self.sem_banco)
        partes = [f"{len(marcadas)} conta(s) marcada(s)"]
        if fora:
            partes.append(f"{fora} ficam de fora")
        if sem_mapa:
            partes.append(f"{sem_mapa} sem pasta no mapa")
        if sem_banco:
            partes.append(f"{sem_banco} sem banco no mapa")
        self.rodape_contas.definir(texto="  ·  ".join(partes))

    # ------------------------------------------------------------- etapa 2
    def gerar(self):
        if self.worker and not self.worker.done():
            return
        try:
            ini, fim = self._periodo()
        except ValueError:
            messagebox.showwarning("Período", "Use datas no formato dd/mm/aaaa.")
            return
        escolhidas = [c for c in self.contas if self.vars_contas.get(c["id"]) and
                      self.vars_contas[c["id"]].get()]
        if not escolhidas:
            messagebox.showinfo("Relatório Mensal", "Marque ao menos uma conta.")
            return
        # Conta sem destino trava ANTES do primeiro download: com o lote no
        # meio do caminho, decidir onde salvar vira improviso.
        orfas = [c["nome"] for c in escolhidas if c["id"] in self.sem_destino]
        if orfas:
            messagebox.showwarning(
                "Contas sem pasta",
                "Estas contas não estão no contas_mc.json e eu não sei onde "
                "salvá-las:\n\n" + "\n".join(f"  {n}" for n in orfas[:10])
                + ("\n  ..." if len(orfas) > 10 else "")
                + "\n\nDesmarque-as ou acrescente-as ao mapa.")
            return

        # Conta sem banco barra pelo mesmo motivo, e no mesmo lugar. O mapa
        # a deixa CARREGAR (uma conta ruim não pode derrubar as outras); quem
        # usa o banco é quem decide, e o Relatório Mensal usa: sem ele o PDF
        # sai "202607  MAIS CONTROLE.pdf" e não se sabe de que banco é.
        travas = contas_mc.impedimentos(
            self.mapa, contas=[c["nome"] for c in escolhidas])
        if travas:
            messagebox.showwarning(
                "Contas sem banco",
                "\n\n".join(travas[:5])
                + ("\n\n..." if len(travas) > 5 else ""))
            return

        # Caminho longo barra aqui pelo mesmo motivo da conta sem destino:
        # é ANTES do primeiro download. Estourar os 260 do Windows aparece
        # como falha de escrita na conta 7 de 34, com causa nada óbvia — e a
        # conferência já existia, sem ninguém chamando. Mede o caminho que
        # vai ser gravado de verdade: só as contas marcadas, e com o período
        # deste lote (um intervalo escreve 17 caracteres a mais que o mês).
        longos = contas_mc.caminhos_longos(
            self.mapa, ini.year, ini.month,
            contas=[c["nome"] for c in escolhidas],
            periodo=self._periodo_no_nome(ini, fim))
        if longos:
            messagebox.showwarning(
                "Caminho longo demais",
                f"Estes destinos passam dos {contas_mc.LIMITE_CAMINHO} "
                "caracteres do Windows e a gravação falharia no meio do "
                "lote:\n\n"
                + "\n".join(f"  {n} ({t} caracteres)" for n, t in longos[:10])
                + ("\n  ..." if len(longos) > 10 else "")
                + "\n\nEncurte a pasta em contas_mc.json ou a raiz dos "
                  "extratos.")
            return

        if self.anx.avisar_se_ocupado("o Relatório Mensal", aba=self):
            return
        self._parar.clear()
        self.q.put(("botoes", "disabled"))
        self.q.put(("progresso", (0, len(escolhidas))))
        self.worker = self.anx.submeter("Relatório Mensal — gerar extratos",
                                        self._t_gerar, escolhidas, ini, fim,
                                        dona=self)

    def _t_gerar(self, contas, ini, fim):
        comeco = time.time()
        ini_txt, fim_txt = f"{ini:%d/%m/%Y}", f"{fim:%d/%m/%Y}"
        ano, mes = ini.year, ini.month          # a PASTA segue o mês do início
        # O NOME, não: mês fechado usa o `202607` de sempre; recorte usa as
        # duas datas. Enquanto os dois usavam o mesmo, pedir 01/07 a 15/07
        # para tirar uma dúvida substituía o extrato de julho já arquivado,
        # e nada barrava — o extrato parcial está completo *para o período
        # pedido*, então `conferir_antes_de_salvar` aprova.
        periodo = self._periodo_no_nome(ini, fim)
        pasta_mes = contas_mc.caminho_do_mes(self.mapa, ano, mes)
        pagina = None
        try:
            # Também aqui, e não só no passo 1: este é o passo que GRAVA, e
            # mapa divergente é o que parte o mês entre duas pastas. Quando
            # estão alinhados não escreve nada, então não polui o registro.
            self._conferir_mapas()
            self.anx.garantir_sessao(self._log)
            pagina = self.anx.mc.page
            # Os ids da lista central são os da API; o fluxo de caixa usa os
            # dele. A ponte é o nome, lido UMA vez da própria tela (aqui, na
            # thread do navegador, que é onde a página pode ser tocada).
            tela = extrato_mc.listar_contas(pagina)
            ids_tela, ausentes, ambiguas = extrato_mc.ids_da_tela(
                [c["nome"] for c in contas], tela)
            self._log(f"\nExtratos de {ini_txt} a {fim_txt} — {len(contas)} conta(s)")
            self._log(f"Pasta do mês: {str(pasta_mes).replace(chr(92), '/')}")
            if periodo:
                self._log(f"Período parcial: os arquivos saem como "
                          f"\"{periodo} ...\", para não substituir o extrato "
                          f"do mês fechado.")

            feitos, vazios, falhas = [], [], []
            for i, conta in enumerate(contas, 1):
                if self._parar.is_set():
                    self._log("\nInterrompido a pedido.")
                    break
                nome = conta["nome"]
                self.q.put(("status", f"{i}/{len(contas)} — {nome[:45]}"))
                marca = time.time()
                try:
                    if nome in ambiguas:
                        raise RuntimeError("aparece mais de uma vez no fluxo "
                                           "de caixa do Mais Controle — baixe "
                                           "pela tela")
                    if nome in ausentes:
                        raise RuntimeError("não aparece no fluxo de caixa do "
                                           "Mais Controle")
                    destino = self.mapa.de(nome)
                    if destino is None:         # a interface já barra, mas o
                        raise RuntimeError("conta sem pasta no mapa")  # mapa manda
                    arquivo = contas_mc.caminho_do_arquivo(self.mapa, destino,
                                                           ano, mes, periodo)

                    extrato_mc.abrir_extrato(pagina, ids_tela[nome], ini_txt, fim_txt)
                    n = extrato_mc.carregar_tudo(pagina, parar=self._parar.is_set)

                    # Confere ANTES de gravar: conta certa e paginação encerrada.
                    # Se o usuário interrompeu, o extrato está pela metade de
                    # propósito — aí não se grava nada.
                    if self._parar.is_set():
                        self._log(f"  {i}/{len(contas)} {nome[:50]} — interrompido, não salvei")
                        break
                    problemas = extrato_mc.conferir_antes_de_salvar(
                        extrato_mc.estado(pagina), nome)
                    if problemas:
                        raise RuntimeError("; ".join(problemas))

                    extrato_mc.salvar_pdf(pagina, arquivo)
                    kb = arquivo.stat().st_size // 1024
                    self._log(f"  {i}/{len(contas)} {nome[:44]} — {n} lançamento(s), "
                              f"{kb} KB, {_fmt_dur(time.time() - marca)}")
                    self._log(f"      → {destino.empresa} / {destino.pasta} / {arquivo.name}")
                    feitos.append(arquivo)
                    if not n:
                        vazios.append(nome)
                except Exception as e:
                    self._log(f"  {i}/{len(contas)} {nome[:50]} — FALHOU: {e}")
                    falhas.append(nome)
                self.q.put(("progresso", (i, len(contas))))

            self._log(f"\n{len(feitos)} extrato(s) gerados em "
                      f"{_fmt_dur(time.time() - comeco)}.")
            if vazios:
                self._log(f"{len(vazios)} sem lançamentos no período: "
                          + ", ".join(vazios[:5]) + (" ..." if len(vazios) > 5 else ""))
            if falhas:
                self._log(f"{len(falhas)} com problema: " + ", ".join(falhas[:5]))
            if feitos:
                self.q.put(("pasta_pronta", pasta_mes))
            self.q.put(("status", f"{len(feitos)} PDF(s) em "
                                  f"{str(pasta_mes).replace(chr(92), '/')}"))
            parado = self._parar.is_set()
            estado = ("erro" if falhas and not feitos else
                      "atencao" if falhas or parado else "ok")
            widgets.registrar_atividade(
                "rel", "Gerar os extratos", estado,
                f"{len(feitos)} PDF(s) do mês"
                + (f" · {len(falhas)} com problema" if falhas else "")
                + (" · interrompido" if parado else ""),
                {"pdfs": len(feitos), "falhas": len(falhas)})
        except Exception as e:
            self._log(f"[!] {e}")
            self.q.put(("status", "Não consegui gerar os extratos."))
            widgets.registrar_atividade("rel", "Gerar os extratos", "erro",
                                        f"parou por erro: {e}"[:120])
        finally:
            # A impressão deixa a página só com o modal: sem restaurar, as
            # outras abas encontrariam um navegador sem app nenhum.
            if pagina is not None:
                extrato_mc.restaurar_pagina(pagina)
            self.q.put(("botoes", "normal"))
