# -*- coding: utf-8 -*-
"""
Anexar Comprovantes — Mais Controle

Fluxo da janela:
  1) Informe o PERÍODO (data de pagamento dos comprovantes) e a PASTA dos
     PDFs renomeados (padrão "VALOR - DESCRIÇÃO - DATA") e clique em
     "Buscar pagamentos" — o app abre o Chrome, ENTRA SOZINHO no Mais Controle
     (com a senha guardada no 🔑 Login) e busca os títulos PAGOS do período.
  2) Marque as CONTAS BANCÁRIAS desejadas (caixas de seleção).
  3) "Casar e anexar": verifica quem já tem comprovante (pula), casa os
     pendentes com os PDFs e anexa. No fim, gera um relatório Excel.

O botão "Abrir o Mais Controle" não é mais um passo: serve para o primeiro
acesso (quando ainda não há senha guardada) e para destravar sessão caída.

Enquanto o robô trabalha, a pessoa pode usar o Mais Controle numa aba SUA do
mesmo Chrome (botão "Minha aba no ERP", na barra de cima): as abas dividem a
sessão, e o robô só toca nas abas dele (ver `mc_client._nova_aba`).

Modo alternativo "Por lista": anexa a partir de um CSV (launchId,valor,arquivo_pdf)
ou de um Excel com aba CERTEZA (coluna link + PDF(s)).
"""
import os
import itertools
import queue
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import date, datetime
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from . import (codigo_barras, config, matcher, mc_api, planilha, credenciais,
               mc_client, origem, preparar_pf)
from .mc_client import MCClient, SemRede

import util
from erp import central

LINK = config.MC_URL_LANCAMENTO
_fmt_dur = util.fmt_dur
_norm = util.norm


#: Formatos partilhados com a Conferência. Moram no util.py para a
#: Conferência não precisar importar nome PRIVADO daqui — import assim cria
#: dependência de mão única entre duas abas e quebra quando uma é reordenada.
_data_api = util.data_api
_fmt_val = util.fmt_val

#: O que conta como "deu certo" nos contadores e no relatório: os quatro da
#: tela mais o `ja_anexado` da API — o mesmo fato do `ja_tinha`, só que dito
#: por quem leu a listagem de anexos em vez da grade.
RESULTADOS_OK = ("anexado", "anexado_sem_tag", "ja_tinha", "ja_anexado", "dry_run")


def anexar_um(mc, api, launch_id: str, valor: str, arquivo, *, paid_id=None,
              doc=None, dry_run: bool = True, valores=None, log=None,
              por_api=None) -> str:
    """UM comprovante: pela API primeiro, pela tela como plano B.

    A API (`mc_api.MCApi.anexar_por_api`) precisa do `paidId` — o comprovante
    mora no SUB-pagamento, e é ele que a listagem e a Conferência olham. Linha
    sem `paidId` (o modo "Por lista" só traz o link da parcela) vai direto pela
    tela, que acha o sub-pagamento pelo valor.

    A tela só entra quando a API diz que NADA subiu (`mc_api.tela_pode_tentar`:
    sem credencial, ou o ERP recusou antes do arquivo sair). Nos outros erros
    — o PUT saiu e a prova não veio, ou o batch nasceu e o PUT falhou — o
    arquivo pode estar lá, e tentar pela tela é comprovante em dobro; o
    resultado vai para o relatório como erro e a pessoa confere no lançamento.
    A retentativa com `resetar()` é só da tela: o POST da API não se repete.
    """
    log = log or (lambda _m: None)
    if por_api is None:
        por_api = config.ANEXAR_POR_API
    if por_api and api is not None and paid_id:
        r = api.anexar_por_api(paid_id, arquivo, log=log, dry_run=dry_run)
        if not mc_api.tela_pode_tentar(r):
            log(f"   pela API -> {r}")
            return r
        log(f"   pela API: {r} — nada subiu; indo pela tela")
    elif por_api:
        log("   sem paidId nesta linha — pela tela")
    r = mc.anexar(launch_id, valor, arquivo, doc=doc, dry_run=dry_run,
                  valores=valores)
    if r.startswith("erro:"):
        log(f"   ({r}) — recarregando o sistema e tentando de novo...")
        mc.resetar()
        r = mc.anexar(launch_id, valor, arquivo, doc=doc, dry_run=dry_run,
                      valores=valores)
    return r


def colunas_que_cabem(larguras: list[int], disponivel: int, espaco: int = 0,
                      teto: int = 4) -> int:
    """Maior número de colunas (até `teto`) em que a grade cabe na largura.

    Os itens entram linha a linha (o i-ésimo vai à coluna i % n), e cada
    coluna tem a largura do seu item mais largo — é assim que o `grid` do Tk
    desenha. Se nem uma coluna cabe, devolve 1: cortar o fim de um nome é
    melhor que esconder uma conta inteira.
    """
    for n in range(min(teto, len(larguras)), 1, -1):
        total = sum(max(larguras[j::n]) + espaco for j in range(n))
        if total <= disponivel:
            return n
    return 1


def _texto_do_erro(e: Exception) -> str:
    """UMA frase para o Registro; o traceback vai para o `diagnostico.log`.

    Falta de internet é recado, não defeito do app: mostra só a orientação.

    O resto despejava o `traceback.format_exc()` inteiro dentro do Registro —
    vinte linhas de Python no campo que a pessoa deveria ler para saber o que
    fazer, e a frase que importava ficava no meio delas. O traceback continua
    existindo, no lugar que o `config.diag` foi feito para guardar: engolir o
    erro na tela, mas deixar o motivo gravado. Só chame de dentro de um
    `except` — é de lá que o `format_exc()` tira o que registrar."""
    if isinstance(e, SemRede):
        return "⚠ " + str(e)
    config.diag(f"{e!r}\n{traceback.format_exc()}")
    return "ERRO: " + (str(e) or
                       "falha sem mensagem — o motivo está no diagnostico.log")


def _candidatos_livres(pe: dict) -> list:
    """Os PDFs que ainda podem ser deste pagamento em dúvida: sem dono, do
    mais provável para o menos. É a ordem da janela e a do relatório."""
    return sorted((c for c in pe["cands"] if c["pdf"]["used_by"] is None),
                  key=lambda c: -c["score"])


def _aplicar_escolhas(duvidas: list, escolhas: dict) -> int:
    """Grava nos pagamentos o PDF que a pessoa escolheu na janela de dúvidas.

    `escolhas` é {índice em `duvidas`: pdf}; quem ficou em dúvida não está
    lá. Um PDF vai para UM pagamento só: chegando repetido, vale o primeiro
    na ordem das dúvidas — a janela já não deixa (escolher de novo muda o
    PDF de lugar), e a trava fica para quem chamar sem ela. PDF que já tem
    dono também não é regravado. Devolve quantas dúvidas viraram CERTEZA."""
    usados = set()
    feitas = 0
    for i, pe in enumerate(duvidas):
        pd = escolhas.get(i)
        if pd is None or id(pd) in usados or pd["used_by"] is not None:
            continue
        usados.add(id(pd))
        pd["used_by"] = pe["paidId"]
        pe["match"] = {"pdf": pd, "ocnf": False, "cc": False,
                       "date": False, "docnum": False, "score": 0}
        pe["pdf"] = pd["fn"]
        pe["motivo"] = "escolhido por você"
        pe["status"] = "CERTEZA"
        feitas += 1
    return feitas


def _data_curta(iso: str) -> str:
    """"2026-09-01" vira "01/09/2026" — o formato que a tabela sabe ordenar
    como data. Outro formato passa como veio."""
    t = str(iso or "")
    if len(t) == 10 and t[4] == "-" and t[7] == "-":
        return f"{t[8:10]}/{t[5:7]}/{t[:4]}"
    return t or "—"


def _sinais(c: dict) -> list[str]:
    """O que bateu num candidato, com o MESMO nome no relatório e na janela.

    `conta` é o PDF ter saído da conta cadastrada no lançamento e `favorecido`
    é quem recebeu bater com o do ERP (regra do dono, 14/09/2026)."""
    # O conflito não é um sinal a favor: é o motivo de o par não ter fechado
    # sozinho. Vai NA FRENTE dos outros, não no lugar deles -- no caso da 2ª via
    # do boleto, a data, a conta e a obra batendo é o que diz que o PDF é dele.
    conflito = ["código de barras DIFERENTE"] if c.get("barras_conflito") else []
    return conflito + [nome for nome, bateu in (("código de barras", c.get("barras")),
                                     ("OC/NF", c.get("ocnf") or c.get("ocerp")),
                                     ("nº longo", c.get("idnum")),
                                     ("documento", c.get("docrec")),
                                     ("conta", c.get("conta")),
                                     ("favorecido", c.get("fav")),
                                     ("centro de custo", c.get("cc")),
                                     ("data", c.get("date"))) if bateu]


def _resumo_cands(pe: dict) -> str:
    """Candidatos que sobraram para um pagamento em dúvida, do mais provável
    para o menos, com o que bateu em cada um — mesmo detalhe que a janela."""
    partes = []
    for c in _candidatos_livres(pe):
        sinais = " + ".join(_sinais(c))
        partes.append(f"{c['pdf']['fn']}  [{sinais or 'só o valor'}]")
    if pe.get("fora_da_conta"):
        partes.append(f"(+{pe['fora_da_conta']} PDF(s) de mesmo valor saídos de "
                      "outra conta, fora da disputa)")
    if pe.get("de_outro_titulo"):
        # Quem confere precisa saber que o PDF existe: se o boleto foi anexado
        # no título errado do ERP, é justamente ele o comprovante deste.
        partes.append(f"(+{pe['de_outro_titulo']} PDF(s) de mesmo valor com o "
                      "código de barras de outro título, fora da disputa)")
    return " || ".join(partes) or "(sem candidatos livres)"


def _abrir_url(url: str):
    """Abre uma URL no navegador padrão. Usa os.startfile (sempre presente no
    executável); só recorre ao módulo webbrowser se aquele falhar — assim o
    app não depende do webbrowser estar embutido no motor."""
    try:
        os.startfile(url)                # Windows: abre no navegador padrão
    except Exception:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass


import widgets

#: O campo de data mora em widgets.py e é usado por TODAS as abas que pedem
#: data. Ficava aqui dentro, e a Conferência tinha de importá-lo desta aba —
#: uma aba dependendo de outra só para reaproveitar um Entry.
CampoData = widgets.CampoData


#: Ordem das submissões entre as vagas: a barra lateral mostra a MAIS RECENTE
#: quando várias abas trabalham ao mesmo tempo (ver `AnexarFrame.ocupado`).
_ordem_das_vagas = itertools.count(1)

#: Vaga parada há mais que isto fecha a SUA aba no Chrome central (dono,
#: 23/10/2026: "depois que a automação acaba a guia fica aberta, aí fica
#: lotado de guias"). A próxima tarefa daquela tela abre outra pelo
#: `garantir_sessao` — alguns segundos, que é o preço de não acumular uma aba
#: por tela usada até o app fechar.
ABA_OCIOSA_SEG = 180


class _Vaga:
    """A "vaga" de UMA aba do app no modo central (plano de 15/10/2026).

    Com o Chrome central ligado, cada aba do app trabalha numa thread SÓ DELA
    e com um `MCClient` SÓ DELA — que no central abre a sua aba no Chrome e
    fecha só ela na saída. Teste do dono na v2.0.238: com Pagamentos do Dia
    buscando, o Saldo de pagamentos levava "Navegador ocupado", porque o app
    ainda tinha UM executor para todas as abas.

    Playwright síncrono: `mc` e `api` só são usados na thread do `executor`.
    O `MCClient` nasce lá dentro, pelo `garantir_sessao` — nunca aqui."""

    def __init__(self, dona):
        self.dona = dona                 # guarda a referência: a chave é id(dona)
        self.executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=f"nav-{type(dona).__name__}")
        self.mc = None
        self.api = None
        self.trabalho_atual = None
        self.rotulo_atual = None
        self.pulso = None
        self.ordem = 0
        #: `time.monotonic()` de quando o último trabalho acabou; None
        #: enquanto trabalha (ou antes do primeiro). Ver `ABA_OCIOSA_SEG`.
        self.livre_desde = None

    def ocupada(self) -> bool:
        fut = self.trabalho_atual
        return fut is not None and not fut.done()


class AnexarFrame(ttk.Frame):
    """Conteúdo do app Anexar Comprovantes (usável sozinho ou como aba)."""

    #: Marca de "qualquer aba" para `ocupado`/`dona_ocupada` sem argumento.
    _QUALQUER = object()
    #: O cabeçalho da tela. A aba "Anexar (novo)" (`anexar_novo`) troca só isto.
    TITULO = "Anexar Comprovantes"
    TRILHA = "Comprovantes  ›  Anexar"
    #: Esta aba é a DONA do navegador do ERP: cria o executor e pulsa o Chrome.
    #: A cópia "Anexar (novo)" é False — usa o navegador desta, como as outras
    #: abas, e não cria executor nem pulso.
    DONO_DO_NAVEGADOR = True
    #: A chave com que o "Casar e anexar" anota a atividade do Início. A
    #: cópia anota com a dela ("anx2"): o "Anexados no mês" segue sendo o
    #: desta aba.
    ATIVIDADE = "anx"

    def __init__(self, master):
        super().__init__(master)
        self.q = queue.Queue()
        self.worker = None
        # TODO o trabalho com o navegador roda nesta ÚNICA thread (exigência
        # do Playwright: os objetos só podem ser usados na thread que os criou).
        self.exec = (ThreadPoolExecutor(max_workers=1)
                     if self.DONO_DO_NAVEGADOR else None)
        self._pausa = Event()   # ⏸ pausado enquanto setado
        self._parar = Event()   # ⏹ interrompe o processo em andamento
        # Events em que a thread do navegador está BLOQUEADA esperando gente
        # (hoje só a janela de dúvidas). `fechar()` precisa soltá-los, senão a
        # thread nunca termina e o processo não morre ao fechar a janela.
        self._esperas: set = set()
        # Quem está com o navegador agora (ver `submeter`/`ocupado`).
        self._trabalho_atual = None
        self._rotulo_atual = None
        # `mc`/`api` são propriedades (ver `mc`, abaixo): fora do modo central
        # leem estes dois; no central, numa thread de vaga, os da vaga.
        self._mc = None                      # MCClient aberto entre as etapas
        self._api = None
        # O pulso do navegador (ver `_pulsar_navegador`) e a trava que o
        # desliga ao sair — depois do `fechar()` o executor não aceita nada.
        self._pulso_nav = None
        self._encerrando = False
        self.ultimo_relatorio = None
        self.pagos = []                      # registros de montar_pagos()
        self._datas_buscadas = None          # período dos `pagos` da tela
        self._simulando = False              # a rodada atual é "Simular"?
        self._nao_tentados = 0               # casados que o "Parar" deixou
        self.vars_contas: dict[str, tk.BooleanVar] = {}

        hoje = date.today()
        self.v_ini = tk.StringVar(value=hoje.replace(day=1).strftime("%d/%m/%Y"))
        self.v_fim = tk.StringVar(value=hoje.strftime("%d/%m/%Y"))
        self.v_pasta = tk.StringVar()
        self.v_lista = tk.StringVar()
        self.v_modo = tk.StringVar(value="auto")
        self.v_dry = tk.BooleanVar(value=False)
        self.v_ign = tk.BooleanVar(value=True)
        self.v_ign_ap = tk.BooleanVar(value=True)
        self._build()
        try:                             # já nasce na cor do tema (sem flash)
            self.aplicar_cores(util.cor_escura(ttk.Style().lookup("TFrame", "background")))
        except Exception:
            pass
        self.after(150, self._drain)
        if self.DONO_DO_NAVEGADOR:
            self.after(1200, self._pulsar_navegador)

    # ---------------------------------------------------------------- layout
    def _build(self):
        PADX = widgets.PADX

        # ---- cabeçalho
        self.cab = widgets.Cabecalho(
            self, self.TITULO,
            "Busca os pagos do período, descobre quem está sem comprovante "
            "e anexa o PDF certo em cada um.",
            trilha=self.TRILHA)
        self.cab.pack(fill="x", padx=PADX, pady=(16, 12))
        # O meio da tela rola quando não cabe (ver `widgets.AreaRolavel`).
        corpo = widgets.AreaRolavel(self)

        # Os dois passos do fluxo vão para o cabeçalho, e o segundo é o verde:
        # anexar é o que esta tela existe para fazer. O resto (login, pausar,
        # parar, abrir relatório) fica embaixo, junto da barra de execução —
        # não são passos, e ficavam do mesmo tamanho dos que são.
        self.b1 = widgets.Botao(self.cab.acoes, "Buscar pagamentos",
                                papel="passo", command=self.conectar)
        self.b1.pack(side="left", padx=(0, 8))
        self.b2 = widgets.Botao(self.cab.acoes, "Casar e anexar", papel="acao",
                                command=self.executar, state="disabled")
        self.b2.pack(side="left")

        # Os cartões passam a ser numerados, e os botões deixam de ser: era o
        # "▶ 1." no botão e a trilha de passos contando a mesma coisa duas
        # vezes. Agora o número está num lugar só.
        self.f_auto = widgets.Cartao(corpo, "Período e pasta dos comprovantes", 1)
        self.f_auto.pack(fill="x", padx=PADX, pady=(0, 12))
        fa = self.f_auto
        linha = ttk.Frame(fa)
        linha.pack(fill="x")
        widgets.Campo(linha, "Pagamento de",
                      lambda p: CampoData(p, self.v_ini)
                      ).pack(side="left", padx=(0, 16))
        widgets.Campo(linha, "Até", lambda p: CampoData(p, self.v_fim)
                      ).pack(side="left")

        pasta = ttk.Frame(fa)
        pasta.pack(fill="x", pady=(12, 0))
        ttk.Label(pasta, text="PASTA DOS PDFs RENOMEADOS", style="Rotulo.TLabel"
                  ).pack(anchor="w", pady=(0, 3))
        campo = ttk.Frame(pasta)
        campo.pack(fill="x")
        ttk.Entry(campo, textvariable=self.v_pasta).pack(side="left", fill="x",
                                                         expand=True)
        widgets.Botao(campo, "Selecionar…", papel="neutro",
                      command=lambda: self.v_pasta.set(
                          (filedialog.askdirectory() or self.v_pasta.get())
                          .replace("\\", "/"))).pack(side="left", padx=(8, 0))

        # As caixas de marcar ficam agrupadas EMBAIXO do formulário, e não
        # espalhadas entre os campos: elas são exceções à regra do lote, e
        # lidas em bloco dá para conferir as duas de uma vez.
        marcas = ttk.Frame(fa)
        marcas.pack(fill="x", pady=(12, 0))
        ttk.Checkbutton(marcas, variable=self.v_ign,
                        text="Ignorar tarifas bancárias, IOF, cesta e pacote "
                             "de serviços").pack(anchor="w")
        ttk.Checkbutton(marcas, variable=self.v_ign_ap,
                        text="Ignorar aportes de capital e distribuição de "
                             "lucros").pack(anchor="w", pady=(4, 0))

        # ---- escolha do modo (entre os blocos 1 e 2)
        self.topo = widgets.Cartao(corpo, "Como casar comprovante e lançamento", 2)
        self.topo.pack(fill="x", padx=PADX, pady=(0, 12))
        ttk.Radiobutton(self.topo, text="Automático — casar pelos nomes dos PDFs",
                        variable=self.v_modo, value="auto",
                        command=self._alternar_modo).pack(anchor="w")
        ttk.Radiobutton(self.topo, text="Por lista pronta (.csv / .xlsx)",
                        variable=self.v_modo, value="lista",
                        command=self._alternar_modo).pack(anchor="w", pady=(4, 0))

        # ---- card: contas
        self.f_contas = widgets.Cartao(corpo, "Contas bancárias — marque as desejadas", 3)
        self.f_contas.pack(fill="x", padx=PADX, pady=(0, 12))
        self.rodape_contas = widgets.RodapeTabela(self.f_contas.acoes)
        self.rodape_contas.pack()
        self.contas_box = ttk.Frame(self.f_contas)
        self.contas_box.pack(fill="x")
        ttk.Label(self.contas_box, style="Tenue.TLabel",
                  text='Clique em "Buscar pagamentos" para listar os pagamentos.'
                  ).pack(anchor="w")

        # ---- card: modo lista (mostrado só no modo "Por lista")
        self.f_lista = widgets.Cartao(corpo, "Lista pronta")
        fl = self.f_lista
        ttk.Label(fl, text="ARQUIVO (.csv ou .xlsx)", style="Rotulo.TLabel"
                  ).pack(anchor="w", pady=(0, 3))
        escolha = ttk.Frame(fl)
        escolha.pack(fill="x")
        ttk.Entry(escolha, textvariable=self.v_lista).pack(side="left", fill="x",
                                                           expand=True)
        widgets.Botao(escolha, "Selecionar…", papel="neutro",
                      command=self._sel_lista).pack(side="left", padx=(8, 0))

        # ---- barra de execução e o que não é passo
        acao = ttk.Frame(self, style="Fundo.TFrame")
        acao.pack(fill="x", padx=PADX, pady=(0, 10))
        btns = ttk.Frame(acao, style="Fundo.TFrame")
        btns.pack(side="right", padx=(16, 0))
        ttk.Checkbutton(btns, text="Simular", variable=self.v_dry,
                        style="Fundo.TCheckbutton").pack(side="left", padx=(0, 10))
        self.b_pause = widgets.Botao(btns, "⏸  Pausar", papel="neutro",
                                     command=self._pausar_toggle,
                                     state="disabled")
        self.b_pause.pack(side="left")
        self.b_stop = widgets.Botao(btns, "⏹  Parar", papel="perigo",
                                    command=self._parar_click, state="disabled")
        self.b_stop.pack(side="left", padx=(8, 0))
        self.b_rel = widgets.Botao(btns, "📄  Abrir relatório", papel="neutro",
                                   command=self._abrir_relatorio,
                                   state="disabled")
        self.b_rel.pack(side="left", padx=(8, 0))
        # "Abrir e acessar" deixou de ser passo: com o login salvo o app entra
        # sozinho. O botão continua aqui, sem número, para o primeiro acesso
        # (quando ainda não há senha guardada) e para destravar sessão caída.
        self.b0 = widgets.Botao(btns, "Abrir o Mais Controle", papel="neutro",
                                command=self.abrir_mc)
        self.b0.pack(side="left", padx=(8, 0))
        self.b_login = widgets.Botao(btns, "🔑  Login", papel="neutro",
                                     command=self._gerenciar_login)
        self.b_login.pack(side="left", padx=(8, 0))

        self.barra_exec = widgets.BarraExecucao(acao)
        self.barra_exec.pack(side="left", fill="x", expand=True)
        # `lbl` e `pb` continuam existindo com os nomes de sempre: o `_drain` e
        # as chamadas de progresso não sabem que a barra virou outro widget.
        self.lbl = self.barra_exec.lbl
        self.pb = self.barra_exec.pb

        # ---- card: registro (cresce quando tem o que mostrar)
        self.reg = widgets.Cartao(self, "Registro", padding=(12, 10))
        self.reg.pack(fill="x", padx=PADX, pady=(0, 12))
        self.log = tk.Text(self.reg, wrap="word", relief="flat", borderwidth=0,
                           highlightthickness=0)
        self.log.pack(fill="both", expand=True)
        widgets.estilo_log(self.log)
        self._mostrar_placeholder()
        widgets.registro_elastico(self.reg, self.log)
        corpo.encaixar(acao, self.reg)
        self._alternar_modo()
        for v in (self.v_ini, self.v_fim):
            v.trace_add("write", self._datas_mudaram)

    def _mostrar_placeholder(self):
        self.log.delete("1.0", "end")
        self.log.insert("end", "\n\n", "ph")
        self.log.insert("end", "O andamento e os resultados aparecerão aqui.\n", "ph")
        self.log.insert("end", "\nSiga os dois passos no alto da tela — o app "
                               "abre o Mais Controle e entra sozinho.\n", "ph")
        self._ph = True

    def _alternar_modo(self):
        if self.v_modo.get() == "auto":
            self.f_lista.pack_forget()
            self.b1.config(state="normal")
        else:
            self.f_lista.pack(fill="x", padx=widgets.PADX, pady=(0, 12),
                              after=self.topo)
            self.b2.config(state="normal")

    def _sel_lista(self):
        f = filedialog.askopenfilename(filetypes=[("Lista", "*.csv *.xlsx")])
        if f:
            self.v_lista.set(f.replace("\\", "/"))

    def _log(self, msg):
        self.q.put(("log", msg))

    # ---------------------------------------------------------------- etapa 1
    def _datas_mudaram(self, *_):
        """Período novo: os pagos da tela são do período antigo."""
        if self.worker and not self.worker.done():
            return          # quem está rodando ainda usa `pagos`; `executar` confere
        if self.pagos and self.v_modo.get() == "auto":
            self.pagos = []
            self.b2.config(state="disabled")
            self.lbl.config(text="O período mudou — clique em Buscar pagamentos.")

    def abrir_mc(self):
        if self.worker and not self.worker.done():
            return
        self.b0.config(state="disabled")
        self.worker = self.submeter("Abrir o Mais Controle", self._t_abrir)

    # ------------------------------------------- navegador compartilhado
    def submeter(self, rotulo: str, fn, *a, dona=None, **k):
        """Manda trabalho para a thread do navegador, registrando o dono.

        Seis abas dividem UM navegador e UMA thread (o Playwright síncrono não
        aceita mais, e o ERP só admite uma sessão por usuário). Sem registrar
        quem está usando, clicar numa segunda aba enquanto a primeira trabalha
        apenas ENFILEIRAVA o pedido: a tela não dizia nada e a segunda tarefa
        começava sozinha vários minutos depois, quando a pessoa já tinha
        desistido e ido fazer outra coisa.

        `dona` é a ABA que pediu — o `rotulo` só descreve a tarefa. A barra
        lateral precisa das duas coisas: qual item marcar com ● e o que
        escrever no rodapé. Sem `dona`, o único jeito de descobrir a aba seria
        adivinhar pelo texto do rótulo.

        MODO CENTRAL (`erp.central.ligado()`): cada `dona` tem a SUA vaga —
        thread e `MCClient` próprios —, e o trabalho vai para o executor dela.
        Dentro da thread, `self.mc`/`self.api` passam a ser os da vaga (ver a
        propriedade `mc`), e por isso `garantir_sessao` e as abas que usam
        `self.anx.mc` no trabalho não precisaram mudar. `dona=None` é a vaga
        do próprio Anexar. Desligado, o caminho de sempre."""
        if self._no_central():
            vaga = self._vaga_de(dona if dona is not None else self)
            loc = self._tls()

            def na_vaga():
                loc.vaga = vaga          # esta thread é da vaga, para sempre
                return fn(*a, **k)

            vaga.livre_desde = None
            fut = vaga.executor.submit(na_vaga)
            vaga.trabalho_atual = fut
            vaga.rotulo_atual = rotulo
            vaga.ordem = next(_ordem_das_vagas)

            def acabou(f, vaga=vaga):
                # Só o último trabalho da vaga liga o relógio: um anterior que
                # termina depois de outro entrar não conta como "parada".
                if vaga.trabalho_atual is f:
                    vaga.livre_desde = time.monotonic()
            fut.add_done_callback(acabou)
            return fut
        fut = self.exec.submit(fn, *a, **k)
        self._trabalho_atual = fut
        self._rotulo_atual = rotulo
        self._dona_atual = dona if dona is not None else self
        return fut

    # ----------------------------------------- vagas do modo central
    def _no_central(self) -> bool:
        """O Chrome central está ligado? Lido UMA vez por janela: o
        `acessos.json` não muda com o app aberto, e a barra lateral pergunta
        `ocupado()` várias vezes por segundo. JSON quebrado vale desligado — o
        `MCClient` dá o recado na hora de abrir."""
        modo = getattr(self, "_modo_central", None)
        if modo is None:
            try:
                modo = bool(central.ligado())
            except Exception as e:                       # noqa: BLE001
                config.diag(f"modo central ilegível: {e!r}")
                modo = False
            self._modo_central = modo
        return modo

    def _tls(self):
        """O `threading.local` das vagas. Nasce na thread da interface (no
        primeiro `submeter`), antes de existir thread de vaga."""
        loc = getattr(self, "_local", None)
        if loc is None:
            loc = self._local = threading.local()
        return loc

    def _trava_das_vagas(self):
        trava = getattr(self, "_vagas_trava", None)
        if trava is None:
            trava = self._vagas_trava = threading.Lock()
        return trava

    def _vaga_de(self, dona, criar: bool = True):
        """A vaga da aba `dona` (criada na hora, se preciso). Criar a vaga
        não toca no Playwright: o executor nasce vazio e o `MCClient` só vem
        pelo `garantir_sessao`, já dentro da thread dela."""
        with self._trava_das_vagas():
            vagas = getattr(self, "_vagas", None)
            if vagas is None:
                vagas = self._vagas = {}
            vaga = vagas.get(id(dona))
            if vaga is None and criar:
                vaga = vagas[id(dona)] = _Vaga(dona)
            return vaga

    def _lista_de_vagas(self) -> list:
        with self._trava_das_vagas():
            return list(getattr(self, "_vagas", {}).values())

    def _vaga_da_thread(self):
        loc = getattr(self, "_local", None)
        return getattr(loc, "vaga", None) if loc is not None else None

    @property
    def mc(self):
        """O `MCClient` de quem pergunta: o da vaga numa thread de vaga
        (central), o de sempre em qualquer outro caso."""
        vaga = self._vaga_da_thread()
        return vaga.mc if vaga is not None else getattr(self, "_mc", None)

    @mc.setter
    def mc(self, valor):
        vaga = self._vaga_da_thread()
        if vaga is not None:
            vaga.mc = valor
        else:
            self._mc = valor

    @property
    def api(self):
        vaga = self._vaga_da_thread()
        return vaga.api if vaga is not None else getattr(self, "_api", None)

    @api.setter
    def api(self, valor):
        vaga = self._vaga_da_thread()
        if vaga is not None:
            vaga.api = valor
        else:
            self._api = valor

    def _vaga_ocupada(self, aba=_QUALQUER):
        """No central: a vaga ocupada da `aba` ou, sem aba, a ocupada mais
        recente (é a que a barra lateral mostra). None se livre."""
        if aba is AnexarFrame._QUALQUER:
            ocupadas = [v for v in self._lista_de_vagas() if v.ocupada()]
            return max(ocupadas, key=lambda v: v.ordem) if ocupadas else None
        vaga = self._vaga_de(aba if aba is not None else self, criar=False)
        return vaga if vaga is not None and vaga.ocupada() else None

    def ocupado(self, aba=_QUALQUER) -> str | None:
        """Rótulo da tarefa que está com o navegador agora, ou None.

        No central, com `aba`, só a vaga dela; sem `aba`, qualquer vaga (a
        mais recente). Desligado, `aba` não muda nada: o navegador é um só."""
        if self._no_central():
            vaga = self._vaga_ocupada(aba)
            return (vaga.rotulo_atual or "outra tarefa") if vaga else None
        fut = self._trabalho_atual
        if fut is not None and not fut.done():
            return self._rotulo_atual or "outra tarefa"
        return None

    def dona_ocupada(self, aba=_QUALQUER):
        """A ABA que está com o navegador agora, ou None (`aba` como em
        `ocupado`: no central, `dona_ocupada(aba=X)` é X ocupada ou None)."""
        if self._no_central():
            vaga = self._vaga_ocupada(aba)
            return vaga.dona if vaga else None
        fut = self._trabalho_atual
        if fut is not None and not fut.done():
            return getattr(self, "_dona_atual", self)
        return None

    def avisar_se_ocupado(self, dona: str, *, aba=None) -> bool:
        """True (e mostra o aviso) se o navegador já estiver em uso.

        `dona` é o texto do aviso ("os Aportes"); `aba` é a aba que vai pedir
        o `submeter` (o mesmo objeto do `dona=` dele; None = o Anexar). No
        central só a vaga dessa aba conta: abas diferentes não se esperam."""
        if self._no_central():
            quem = self.ocupado(aba=aba)
        else:
            quem = self.ocupado()
        if not quem:
            return False
        # O aviso vira oferta: é na hora em que a pessoa bate na parede que
        # ela quer a porta. A aba dela não disputa o robô — só a thread do
        # navegador é uma, e o ERP divide a sessão entre as abas.
        if messagebox.askyesno(
                "Navegador ocupado",
                f"O navegador está ocupado com: {quem}.\n\n"
                f"O app usa um navegador só, então {dona} precisa esperar "
                f"terminar.\n\nEnquanto isso, quer abrir uma aba SUA no "
                f"Chrome do app para usar o Mais Controle?"):
            self.abrir_minha_aba()
        return True

    # ------------------------------------------------- a aba da pessoa
    def abrir_minha_aba(self):
        """Botão ↗ Minha aba no ERP (e o "sim" do aviso de navegador ocupado).

        Três situações, e o que muda é POR ONDE a aba entra:

        - Chrome aberto e o robô trabalhando: a thread do navegador está
          tomada, então a aba entra por fora, pelo chrome.exe
          (`mc_client.abrir_aba_por_fora`). É o caso que motivou tudo isto.
        - Chrome aberto e livre: pela thread, com o Playwright — que também
          traz para a frente uma aba sua que já exista.
        - Chrome fechado: abre o Chrome, entra no ERP e aí abre a aba. Se a
          thread estiver ocupada justamente abrindo o Chrome, espera.

        `mc.fechado` e não `mc.vivo()`: este método roda na thread da
        interface, e `vivo()` fala com o navegador — coisa da thread dele.

        MODO CENTRAL: nenhuma das três. A aba nunca é de um robô nem passa por
        vaga: o Chrome central sobe se preciso e a aba entra pelo endpoint de
        depuração (`mc_client.abrir_aba_central`), numa thread à parte —
        subir o Chrome leva segundos e a janela não pode congelar."""
        if self._no_central():
            self._em_segundo_plano(self._t_minha_aba_central)
            return
        mc = self.mc
        ocupado = self.ocupado()
        if mc is not None and not mc.fechado and ocupado:
            if mc_client.abrir_aba_por_fora():
                self._log("Abri uma aba sua no Chrome do app. Use o Mais "
                          "Controle nela à vontade — só não feche a janela, "
                          f"que o robô ainda está em: {ocupado}.")
            else:
                messagebox.showinfo(
                    "Minha aba no ERP",
                    "Não achei o chrome.exe para abrir a aba por aqui.\n\n"
                    "Na janela do Chrome do app, aperte Ctrl+T e entre no "
                    "Mais Controle: a sessão já está lá.")
            return
        if ocupado:
            messagebox.showinfo(
                "Minha aba no ERP",
                f"O app está em: {ocupado}. Assim que o Chrome estiver "
                "aberto, clique de novo.")
            return
        self.submeter("Minha aba no ERP", self._t_minha_aba)

    def _em_segundo_plano(self, fn):
        threading.Thread(target=fn, name="minha-aba", daemon=True).start()

    def _t_minha_aba_central(self):
        """Fora da interface e fora das vagas: só HTTP no CDP local, nada de
        Playwright. O recado vai pela fila (`_log`), nunca por messagebox."""
        try:
            a = central.acesso()
            if a is None:
                raise RuntimeError("o Chrome central não está configurado")
            central.garantir_chrome(a)
            if mc_client.abrir_aba_central(a, config.MC_URL_PAGAMENTOS):
                self._log("Sua aba está aberta no Chrome do app. O robô trabalha "
                          "na dele e não mexe na sua — só não feche a janela.")
                return
            self._log("Não consegui abrir a sua aba por aqui. Na janela do "
                      "Chrome do app, aperte Ctrl+T e entre no Mais Controle: "
                      "a sessão já está lá.")
        except Exception as e:                           # noqa: BLE001
            config.diag(f"minha aba no central: {e!r}")
            self._log(f"Não consegui abrir a sua aba ({e}). Na janela do "
                      "Chrome do app, aperte Ctrl+T e entre no Mais Controle.")

    def _t_minha_aba(self):
        try:
            self.garantir_sessao()
            self.mc.abrir_aba_da_pessoa()
            self._log("Sua aba está aberta no Chrome do app. O robô trabalha "
                      "na dele e não mexe na sua — só não feche a janela.")
        except Exception as e:
            self._log(_texto_do_erro(e))

    @staticmethod
    def _fechar_aba_da_vaga(vaga, mc):
        """Fecha a aba do Chrome central desta vaga — na thread DELA.

        Solta `mc`/`api` antes de sair: a próxima tarefa da tela acha a vaga
        sem cliente e o `garantir_sessao` abre outro. O `__exit__` do
        `MCClient` central fecha só a aba dele; o Chrome fica de pé.

        Aba do robô À VISTA (a pessoa olhando a tela dele, ou usando a aba
        que o ERP abriu a partir dela) não fecha: o relógio recomeça e a
        próxima tentativa é daqui a `ABA_OCIOSA_SEG`."""
        try:
            a_vista = mc.alguma_aba_a_vista()
        except Exception as e:
            config.diag(f"aba parada de {type(vaga.dona).__name__}: não "
                        f"consegui ver se está à vista: {e!r}")
            a_vista = False
        if a_vista:
            vaga.livre_desde = time.monotonic()
            return
        if vaga.mc is mc:
            vaga.mc = None
            vaga.api = None
        vaga.livre_desde = None
        try:
            mc.__exit__(None, None, None)
        except Exception as e:
            config.diag(f"aba parada de {type(vaga.dona).__name__} "
                        f"não fechou limpa: {e!r}")

    def _pulsar_navegador(self):
        """A cada ~1 s com o navegador livre, uma ida curta até ele.

        É o que faz um download da aba da pessoa aparecer na Downloads na
        hora, e o fechamento do Chrome ser notado antes do próximo clique:
        no Playwright síncrono os eventos só chegam durante uma chamada, e
        com o robô parado não há chamada nenhuma (ver `MCClient.pulsar`).
        Não conta como trabalho — `ocupado()` continua None."""
        if self._encerrando:
            return
        if self._no_central():
            # Cada vaga pulsa o SEU cliente, no executor DELA: o objeto do
            # Playwright nunca cruza de thread. Vaga trabalhando não pulsa
            # (as chamadas dela já entregam os eventos). Vaga parada há mais de
            # `ABA_OCIOSA_SEG` fecha a aba dela em vez de pulsar.
            agora = time.monotonic()
            for vaga in self._lista_de_vagas():
                try:
                    mc = vaga.mc
                    if (mc is not None and not vaga.ocupada()
                            and (vaga.pulso is None or vaga.pulso.done())):
                        if (vaga.livre_desde is not None
                                and agora - vaga.livre_desde >= ABA_OCIOSA_SEG):
                            vaga.pulso = vaga.executor.submit(
                                self._fechar_aba_da_vaga, vaga, mc)
                        elif not mc.fechado:
                            vaga.pulso = vaga.executor.submit(mc.pulsar)
                except Exception as e:
                    config.diag(f"pulso do navegador (vaga): {e!r}")
            self.after(1200, self._pulsar_navegador)
            return
        try:
            mc = self.mc
            if (mc is not None and not mc.fechado and self.ocupado() is None
                    and (self._pulso_nav is None or self._pulso_nav.done())):
                self._pulso_nav = self.exec.submit(mc.pulsar)
        except Exception as e:
            config.diag(f"pulso do navegador: {e!r}")
        self.after(1200, self._pulsar_navegador)

    def garantir_sessao(self, log=None):
        """Abre o Chrome e prepara a API, se ainda não estiverem prontos.
        Deve rodar na thread do navegador: `self.exec` ou, no modo central,
        a thread da vaga de quem pediu (aí `self.mc` é o cliente da vaga).

        Duas coisas que faltavam e davam erro longe da causa:

        1. o retorno de `garantir_login()` era ignorado. Sem sessão, o ERP
           responde com a grade VAZIA em vez de erro, e o que chegava ao
           usuário era "a grade não carregou nenhuma linha" — que parece
           layout mudado e é sessão faltando;
        2. com `self.mc` já aberto, ninguém revalidava nada. Mas o ERP aceita
           UMA sessão por usuário: a API de saldos da Conciliação derruba a do
           navegador, e a aba seguinte reaproveitava um Chrome deslogado.
        """
        log = log or self._log

        # NAVEGADOR MORTO É OUTRA COISA DE SESSÃO CAÍDA, e tratá-los igual era
        # o que obrigava a fechar o app para trocar de aba. Quem fecha a janela
        # do Chrome no X — ou tem o Chrome morto por outro motivo — deixa este
        # objeto apontando para nada: a aba seguinte chamava `esta_logado()`
        # nele, tomava erro de Playwright, e não havia caminho de volta sem
        # reiniciar. Aqui o app simplesmente abre outro.
        if self.mc is not None and not self.mc.vivo():
            log("A janela do Chrome não está mais aberta — abrindo outra...")
            try:
                self.mc.__exit__(None, None, None)
            except Exception:
                pass                      # já estava morto; o que importa é soltar
            self.mc = None
            self.api = None

        if self.mc is None:
            log("Abrindo o Chrome e entrando no Mais Controle...")
            self.mc = MCClient(log=log).__enter__()
            self.api = mc_api.MCApi(self.mc)
            if not self.mc.garantir_login():
                raise RuntimeError(
                    "não consegui entrar no Mais Controle.\n"
                    "Sem a sessão do navegador o ERP devolve as telas vazias, "
                    "e o resultado sairia errado — por isso parei aqui.\n"
                    "Entre na janela do Chrome que abriu e rode de novo.")
            log("Enquanto o app trabalha, você pode usar o Mais Controle "
                "numa aba sua: botão ↗ Minha aba no ERP, na barra de cima "
                "(ou Ctrl+T na janela do Chrome). Só não feche a janela.")
        elif not self.mc.esta_logado():
            log("A sessão do Mais Controle caiu — entrando de novo...")
            if not self.mc.garantir_login():
                raise RuntimeError(
                    "a sessão do Mais Controle caiu e não consegui refazer.\n"
                    "Entre na janela do Chrome que está aberta e rode de novo.")
        return self.api

    def _gerenciar_login(self):
        """Botão 🔑 Login: cadastrar/trocar/remover o login salvo."""
        def done(creds):
            if creds and creds[2]:
                try:
                    credenciais.salvar(creds[0], creds[1])
                    self.lbl.config(text="Login salvo neste computador.")
                except Exception as e:
                    messagebox.showerror("Erro", f"Não consegui salvar o login:\n{e}")
        self._mostrar_dialogo_login(done)

    def _mostrar_dialogo_login(self, on_done):
        """Diálogo de login (thread principal). Chama on_done((email, senha,
        salvar)) ao confirmar, ou on_done(None) ao cancelar."""
        top = tk.Toplevel(self)
        top.title("Login do Mais Controle")
        top.transient(self.winfo_toplevel())
        top.resizable(False, False)
        widgets.barra_de_titulo(top)
        top.attributes("-topmost", True)     # fica à frente da janela do Chrome
        top.lift()
        top.after(50, top.focus_force)
        salvos = credenciais.carregar()
        ttk.Label(top, wraplength=380, justify="left",
                  text="Entre com seu login do Mais Controle. Ele é salvo cifrado "
                       "neste computador (login automático nas próximas vezes)."
                  ).grid(row=0, column=0, columnspan=2, padx=14, pady=(14, 10), sticky="w")
        v_email = tk.StringVar(value=(salvos[0] if salvos else ""))
        v_senha = tk.StringVar(value=(salvos[1] if salvos else ""))
        v_salvar = tk.BooleanVar(value=True)
        ttk.Label(top, text="E-mail").grid(row=1, column=0, sticky="w", padx=14)
        ttk.Entry(top, textvariable=v_email, width=42
                  ).grid(row=2, column=0, columnspan=2, padx=14, sticky="we")
        ttk.Label(top, text="Senha").grid(row=3, column=0, sticky="w", padx=14, pady=(8, 0))
        e_senha = ttk.Entry(top, textvariable=v_senha, width=42, show="•")
        e_senha.grid(row=4, column=0, columnspan=2, padx=14, sticky="we")
        ttk.Checkbutton(top, text="Salvar neste computador (entrar automaticamente)",
                        variable=v_salvar).grid(row=5, column=0, columnspan=2,
                                                sticky="w", padx=14, pady=10)
        bar = ttk.Frame(top)
        bar.grid(row=6, column=0, columnspan=2, sticky="we", padx=14, pady=(0, 14))

        def concluir(creds):
            top.destroy()
            on_done(creds)

        def confirmar():
            email, senha = v_email.get().strip(), v_senha.get()
            if not email or not senha:
                messagebox.showwarning("Login", "Preencha e-mail e senha.")
                return
            concluir((email, senha, v_salvar.get()))

        b_ok = widgets.Botao(bar, "Entrar", papel="acao", command=confirmar)
        b_ok.pack(side="right")
        widgets.Botao(bar, "Cancelar", papel="neutro",
                      command=lambda: concluir(None)
                      ).pack(side="right", padx=(0, 8))
        if salvos:
            ttk.Button(bar, text="Remover login salvo",
                       command=lambda: (credenciais.apagar(), concluir(None))
                       ).pack(side="left")
        top.protocol("WM_DELETE_WINDOW", lambda: concluir(None))
        e_senha.focus_set()
        top.grab_set()

    def _t_abrir(self):
        inicio = time.time()
        self._log(f"⏱ Etapa 1 — início: {time.strftime('%H:%M:%S')}")
        try:
            self.garantir_sessao()
            self._log("Mais Controle aberto. Agora confira o período e a pasta dos "
                      "PDFs e clique em \"1. Buscar pagamentos\".")
            self._log(f"⏱ Etapa 1 — fim: {time.strftime('%H:%M:%S')} "
                      f"({_fmt_dur(time.time() - inicio)})")
        except Exception as e:
            self._log(_texto_do_erro(e))
            # Fecha o Chrome ANTES de soltar a referência. Sem isto o processo
            # ficava órfão segurando o perfil, e a tentativa seguinte batia em
            # "profile is already in use" — erro que não lembra em nada a causa.
            try:
                if self.mc:
                    self.mc.__exit__(None, None, None)
            except Exception as e2:
                config.diag(f"_t_abrir: o Chrome não fechou depois do erro: {e2!r}")
            self.mc = None
            self.api = None
        self.q.put(("reabilitar0", None))

    def aplicar_cores(self, escuro: bool):
        """Cor do registro. As legendas seguem o tema sozinhas.

        Só o `tk.Text` precisa disso: ele é widget clássico e não tem estilo
        do ttk. Tudo que virou "Apoio.TLabel" se reconfigura em `widgets`."""
        try:
            widgets.estilo_log(self.log, escuro)
        except tk.TclError:
            pass

    # -------------------------------------------------------- pausar / parar
    def _pausar_toggle(self):
        if self._pausa.is_set():
            self._pausa.clear()
            self.b_pause.config(text="⏸ Pausar")
            self.lbl.config(text="Retomando...")
        else:
            self._pausa.set()
            self.b_pause.config(text="▶ Continuar")
            self.lbl.config(text="⏸ Pausado.")

    def _parar_click(self):
        self._parar.set()
        self._pausa.clear()
        self.b_pause.config(text="⏸ Pausar")
        self.lbl.config(text="Parando...")

    def _checar_pausa(self) -> bool:
        """Bloqueia enquanto pausado; retorna True se o usuário mandou parar."""
        while self._pausa.is_set() and not self._parar.is_set():
            time.sleep(0.3)
        return self._parar.is_set()

    # ------------------------------------------------------------ relatório
    def _abrir_relatorio(self):
        if self.ultimo_relatorio and Path(self.ultimo_relatorio).exists():
            try:
                os.startfile(self.ultimo_relatorio)
            except OSError as e:
                messagebox.showerror("Erro", f"Não consegui abrir o relatório:\n{e}")
        else:
            messagebox.showinfo("Relatório", "Nenhum relatório gerado ainda.")

    # ------------------------------------------------------ resolver dúvidas
    def _janela_duvidas(self, duvidas, ev):
        """Janela para o usuário escolher o PDF certo dos casamentos em dúvida.

        Mostra o pagamento INTEIRO (descrição sem cortar, centro de custo, nº
        doc, categoria, conta) e, para cada PDF candidato, o que bateu e o que
        não bateu — é isso que permite decidir sem abrir o Mais Controle. Dá
        também para abrir o PDF na hora, para conferir o comprovante.

        É LISTA + DETALHE: em cima, uma linha por pagamento; embaixo, o
        detalhe de UM deles, remontado a cada troca. São os mesmos widgets
        com 3 dúvidas ou com 300. Até 11/09/2026 era um bloco inteiro por
        dúvida (moldura, seis rótulos, tabela, botões) empilhado num Canvas
        rolável, e cada bloco que entrava fazia o Canvas recalcular a
        geometria dos anteriores: medido com a janela fora da tela, 184
        dúvidas davam 2.032 widgets e 86 s só de geometria, antes de desenhar
        um pixel — o "Não está respondendo" do Windows, e depois a rolagem
        arrastando duas mil janelas nativas. A mesma tabela num frame comum
        custa milésimos. Lista que cresce com o dado é UMA Treeview."""
        if not duvidas:
            ev.set()
            return
        pasta = Path(self.v_pasta.get() or ".")
        top = tk.Toplevel(self)
        top.title(f"Resolver dúvidas ({len(duvidas)})")
        top.transient(self.winfo_toplevel())
        widgets.barra_de_titulo(top)
        try:
            top.geometry(f"{min(1180, self.winfo_screenwidth() - 80)}"
                         f"x{min(780, self.winfo_screenheight() - 120)}")
        except tk.TclError:
            pass
        ttk.Label(top, wraplength=1120, justify="left",
                  text=f"O app não teve certeza em {len(duvidas)} pagamento(s): "
                       "havia mais de um PDF com o mesmo valor, ou nenhum sinal "
                       "forte (OC/NF, centro de custo, data) para decidir. "
                       "Escolha o PDF certo em cada um — ou deixe em dúvida "
                       "para decidir depois pelo relatório.\n"
                       "Clique no pagamento, escolha o PDF na tabela de baixo "
                       "e tecle Enter para ir ao próximo em dúvida. Dois "
                       "cliques no PDF abrem o arquivo."
                  ).pack(anchor="w", padx=12, pady=(10, 6))

        em_duvida, escolhido = "· em dúvida", "✓ escolhido"
        #: índice em `duvidas` -> PDF escolhido. Quem fica em dúvida não entra.
        escolha = {}
        #: Os candidatos de cada dúvida, calculados UMA vez: nada é anexado
        #: enquanto a janela está aberta, então os PDFs livres não mudam.
        cands_de = [_candidatos_livres(pe) for pe in duvidas]
        #: A dúvida que está no detalhe e, da tabela de baixo, iid -> candidato.
        atual = {"i": None, "mapa": {}}

        rodape = ttk.Frame(top)
        rodape.pack(side="bottom", fill="x", padx=12, pady=10)

        # ---- em cima: um pagamento por linha
        caixa = ttk.Frame(top)
        caixa.pack(fill="x", padx=12, pady=(4, 0))
        lista = ttk.Treeview(caixa, columns=("situacao", "valor", "data", "conta",
                                             "favorecido", "pdfs"),
                             show="headings", selectmode="browse", height=9)
        for col, cab, larg, estica, lado in (
                ("situacao", "Situação", 120, False, "w"),
                ("valor", "Valor", 95, False, "e"),
                ("data", "Data", 90, False, "w"),
                ("conta", "Conta", 290, False, "w"),
                ("favorecido", "Favorecido", 330, True, "w"),
                ("pdfs", "PDFs", 55, False, "e")):
            lista.heading(col, text=cab)
            lista.column(col, width=larg, anchor=lado, stretch=estica)
        widgets.estilo_tabela(lista)
        rola = ttk.Scrollbar(caixa, orient="vertical", command=lista.yview)
        lista.configure(yscrollcommand=rola.set)
        rola.pack(side="right", fill="y")
        lista.pack(side="left", fill="x", expand=True)
        for i, pe in enumerate(duvidas):
            lista.insert("", "end", iid=str(i),
                         values=(em_duvida, _fmt_val(pe["valor"]),
                                 _data_curta(pe["dataFull"]), pe["conta"],
                                 pe.get("favorecido") or "—", len(cands_de[i])),
                         tags=widgets.linha_zebrada(i))

        # ---- embaixo: o detalhe do pagamento selecionado
        bloco = ttk.LabelFrame(top)
        bloco.pack(fill="both", expand=True, padx=12, pady=(8, 0))
        campos = {}
        for rotulo in ("Favorecido", "Descrição", "Centro de custo", "Nº doc",
                       "Categoria"):
            campos[rotulo] = ttk.Label(bloco, wraplength=1080, justify="left")
            campos[rotulo].pack(anchor="w", padx=8)
        qtd = ttk.Label(bloco)
        qtd.pack(anchor="w", padx=8, pady=(8, 2))
        # Os botões entram ANTES da tabela, pelo pé: com a janela baixa quem
        # encolhe é a tabela, e não a fileira de botões que some por baixo.
        botoes = ttk.Frame(bloco)
        botoes.pack(side="bottom", fill="x", padx=8, pady=(0, 6))
        caixa_tv = ttk.Frame(bloco)
        caixa_tv.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        tv = ttk.Treeview(caixa_tv, columns=("sinais", "arquivo", "data", "desc"),
                          show="headings", selectmode="browse", height=6)
        for col, cab, larg, estica in (("sinais", "O que bateu", 190, False),
                                       ("arquivo", "Arquivo", 470, False),
                                       ("data", "Data do PDF", 85, False),
                                       ("desc", "Descrição do PDF", 290, True)):
            tv.heading(col, text=cab)
            tv.column(col, width=larg, anchor="w", stretch=estica)
        # A lista chega ordenada pelo SCORE, que é a ordem certa para
        # decidir. Clicar no cabeçalho reordena por arquivo ou por data —
        # é como se acha "aquele PDF de terça" quando os candidatos têm
        # todos o mesmo valor e sinais parecidos.
        #
        # `fixos`: a linha "(deixar em dúvida)" é uma OPÇÃO, não um
        # candidato. Ordenar a lista não pode enterrá-la entre os
        # arquivos — ela é a saída de quem não vai decidir agora.
        widgets.estilo_tabela(tv, fixos=("_nada",))
        rola_tv = ttk.Scrollbar(caixa_tv, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=rola_tv.set)
        rola_tv.pack(side="right", fill="y")
        tv.pack(side="left", fill="both", expand=True)

        def _titulo(pe):
            vals = sorted(set(pe.get("valores") or [pe["valor"]]))
            titulo = f" R$ {_fmt_val(pe['valor'])}"
            outros = [v for v in vals if v != pe["valor"]]
            if outros:
                titulo += (" (pago; nominal "
                           + ", ".join(_fmt_val(v) for v in outros) + ")")
            return titulo + f" — {pe['dataFull']} — {pe['conta']} "

        def _pintar_candidatos():
            """O "O que bateu" de cada PDF, com ⚠ no que já foi escolhido
            para OUTRO pagamento — escolher esse o muda de lugar."""
            i = atual["i"]
            for iid, c in atual["mapa"].items():
                outro = any(pd is c["pdf"] for j, pd in escolha.items() if j != i)
                sinais = " ".join("✔ " + s for s in _sinais(c))
                tv.set(iid, "sinais",
                       ("⚠ já escolhido em outro · " if outro else "")
                       + (sinais or "só o valor bate"))
                # A listra pela POSIÇÃO, como o `_rezebrar` da ordenação faz.
                tv.item(iid, tags=widgets.linha_zebrada(
                    tv.index(iid), "atencao" if outro else ""))

        def _mostrar(i):
            atual["i"] = i
            pe = duvidas[i]
            bloco.configure(text=_titulo(pe))
            doc = pe["doc"] or "—"
            if pe.get("ocs"):
                doc += "     OC/NF: " + ", ".join(pe["ocs"])
            for rotulo, texto in (("Favorecido", pe.get("favorecido") or "—"),
                                  ("Descrição", pe["desc"] or "(sem descrição)"),
                                  ("Centro de custo", "; ".join(pe["works"]) or "—"),
                                  ("Nº doc", doc),
                                  ("Categoria", pe.get("categoria") or "—")):
                campos[rotulo].configure(text=f"{rotulo}: {texto}")
            aviso.configure(text="")
            qtd.configure(text=f"{len(cands_de[i])} PDF(s) livre(s) com esse valor:")
            tv.delete(*tv.get_children())
            tv.insert("", "end", iid="_nada",
                      values=("—", "(deixar em dúvida)", "", ""))
            atual["mapa"] = {}
            for k, c in enumerate(cands_de[i]):
                pd = c["pdf"]
                dt = pd["data"]
                tv.insert("", "end", iid=f"c{k}",
                          values=("", pd["fn"], f"{dt[:2]}/{dt[2:]}" if dt else "—",
                                  pd["desc"]))
                atual["mapa"][f"c{k}"] = c
            # A ordem que a pessoa pediu no cabeçalho continua valendo na
            # dúvida seguinte: reordenar a cada troca seria desfazê-la.
            ordem = getattr(tv, "_ordenacao", {})
            if ordem.get("coluna"):
                widgets.ordenar_tabela(tv, ordem["coluna"], ordem["descendente"])
            _pintar_candidatos()
            alvo = next((iid for iid, c in atual["mapa"].items()
                         if c["pdf"] is escolha.get(i)), "_nada")
            tv.selection_set(alvo)
            tv.focus(alvo)
            tv.see(alvo)

        def _ao_trocar(_e=None):
            sel = lista.selection()
            if sel and int(sel[0]) != atual["i"]:
                _mostrar(int(sel[0]))

        def _ao_escolher(_e=None):
            # O <<TreeviewSelect>> entra na FILA do Tk: quando chega, a tabela
            # já pode ser a da dúvida seguinte. Por isso lê o estado de agora
            # e não o do clique — e a seleção que o `_mostrar` repôs volta
            # aqui como "nada mudou".
            i = atual["i"]
            if i is None:
                return
            c = atual["mapa"].get((tv.selection() or [None])[0])
            pd = c["pdf"] if c else None
            if pd is escolha.get(i):
                return
            if pd is None:
                escolha.pop(i, None)
            else:
                for j in [j for j, x in escolha.items() if x is pd and j != i]:
                    del escolha[j]
                    lista.set(str(j), "situacao", em_duvida)
                    aviso.configure(
                        text=f"Este PDF estava em R$ {_fmt_val(duvidas[j]['valor'])}"
                             f" — {duvidas[j]['conta']}, que voltou para em dúvida.")
                escolha[i] = pd
            lista.set(str(i), "situacao", escolhido if i in escolha else em_duvida)
            _pintar_candidatos()
            _placar()

        def _proxima(_e=None):
            """Vai ao próximo pagamento AINDA em dúvida, na ordem da lista."""
            ordem = list(lista.get_children())
            k = ordem.index(str(atual["i"])) if str(atual["i"]) in ordem else -1
            depois = ordem[k + 1:] + ordem[:k + 1]
            if depois:
                alvo = next((x for x in depois if int(x) not in escolha), depois[0])
                lista.selection_set(alvo)
                lista.focus(alvo)
                lista.see(alvo)
            return "break"

        def _abrir_pdf():
            c = atual["mapa"].get((tv.selection() or [None])[0])
            if c is None:
                messagebox.showinfo("Abrir PDF",
                                    "Selecione um dos arquivos da lista.",
                                    parent=top)
                return
            alvo = pasta / c["pdf"]["fn"]
            try:
                os.startfile(str(alvo))
            except OSError as e:
                messagebox.showerror("Erro", f"Não consegui abrir:\n{alvo}\n\n{e}",
                                     parent=top)

        def _duplo(e):
            # Só na LINHA: dois cliques no cabeçalho são duas ordenações, e
            # abriam o PDF que estivesse selecionado.
            if tv.identify_region(e.x, e.y) in ("cell", "tree"):
                _abrir_pdf()

        def _ir_para_os_pdfs(_e=None):
            tv.focus_set()
            return "break"

        aviso = ttk.Label(botoes, style="Atencao.TLabel")
        aviso.pack(side="left")
        ttk.Button(botoes, text="Abrir lançamento no navegador",
                   command=lambda: _abrir_url(
                       LINK + str(duvidas[atual["i"]]["launchId"]))
                   ).pack(side="right")
        ttk.Button(botoes, text="📄  Abrir PDF selecionado", command=_abrir_pdf
                   ).pack(side="right", padx=(0, 8))
        ttk.Button(botoes, text="Próxima em dúvida  ▸", command=_proxima
                   ).pack(side="right", padx=(0, 8))

        def _placar():
            n = len(escolha)
            placar.configure(text=f"{n} de {len(duvidas)} decidida(s)")
            b_ok.configure(text="✔  Confirmar escolhas" + (f" ({n})" if n else ""))

        def concluir(confirmar):
            # Com a lista inteira numa tela só, escolher trinta PDFs vira
            # coisa de minutos — e perdê-los num X sem querer, também.
            if not confirmar and escolha and not messagebox.askyesno(
                    "Resolver dúvidas",
                    f"Você já escolheu {len(escolha)} PDF(s). Sair assim deixa "
                    "TODOS em dúvida.\n\nDescartar as escolhas?",
                    icon="warning", default="no", parent=top):
                return
            if confirmar:
                _aplicar_escolhas(duvidas, escolha)
            top.destroy()
            ev.set()

        b_ok = widgets.Botao(rodape, "✔  Confirmar escolhas", papel="acao",
                             command=lambda: concluir(True))
        b_ok.pack(side="left")
        widgets.Botao(rodape, "Deixar todas em dúvida", papel="neutro",
                      command=lambda: concluir(False)).pack(side="left", padx=10)
        placar = ttk.Label(rodape, style="Apoio.TLabel")
        placar.pack(side="right")

        lista.bind("<<TreeviewSelect>>", _ao_trocar)
        lista.bind("<Return>", _ir_para_os_pdfs)
        tv.bind("<<TreeviewSelect>>", _ao_escolher)
        tv.bind("<Double-1>", _duplo)
        tv.bind("<Return>", _proxima)
        top.protocol("WM_DELETE_WINDOW", lambda: concluir(False))
        _placar()
        _mostrar(0)
        lista.selection_set("0")
        lista.focus("0")
        lista.focus_set()
        top.grab_set()

    # ---------------------------------------------------------------- etapa 2
    def conectar(self):
        ini, fim = _data_api(self.v_ini.get()), _data_api(self.v_fim.get())
        if not ini or not fim:
            messagebox.showerror("Erro", "Datas inválidas. Use dd/mm/aaaa."); return
        if self.v_modo.get() == "auto" and not Path(self.v_pasta.get() or "").is_dir():
            messagebox.showerror("Erro", "Selecione a pasta dos PDFs renomeados."); return
        self.b1.config(state="disabled")
        # Busca nova: os pagos do período antigo não podem ser casados se ela
        # falhar. No modo "Por lista" o botão não depende deles.
        self.pagos = []
        self._datas_buscadas = (self.v_ini.get(), self.v_fim.get())
        if self.v_modo.get() == "auto":
            self.b2.config(state="disabled")
        self.log.delete("1.0", "end"); self._ph = False
        self.lbl.config(text="Conectando...")
        self.pb.config(mode="indeterminate")
        self.pb.start(12)
        self.worker = self.submeter("Anexar — buscar pagamentos",
                                    self._t_conectar, ini, fim)

    def _t_conectar(self, ini, fim):
        inicio = time.time()
        self._log(f"⏱ Etapa 2 — início: {time.strftime('%H:%M:%S')}")

        def st(msg):                      # atualiza o texto de status da janela
            self.q.put(("status", msg))
        try:
            if self.mc is None:
                st("Abrindo o Chrome — faça o login se for pedido...")
            self.garantir_sessao()
            st("Capturando credenciais da tela de Pagamentos...")
            if not self.api.capturar_credenciais(self._log):
                raise RuntimeError("Não capturei a lista de pagamentos.")
            st("Buscando títulos pagos do período no servidor...")
            self._log(f"Buscando títulos PAGOS de {ini} a {fim} (todas as contas)...")

            def log_pg(m):
                self._log(m)
                st("Buscando títulos pagos — " + m.strip(" .") + "...")
            lanc = self.api.listar_pagos(ini, fim, log_pg)
            st("Organizando as contas bancárias...")
            self.pagos = mc_api.montar_pagos(lanc)
            contas = sorted({p["conta"] for p in self.pagos if p["conta"]})
            self._log(f"{len(lanc)} lançamento(s), {len(self.pagos)} pagamento(s), "
                      f"{len(contas)} conta(s) encontradas.")
            self._log(f"⏱ Etapa 2 — fim: {time.strftime('%H:%M:%S')} "
                      f"({_fmt_dur(time.time() - inicio)})")
            self.q.put(("contas", contas))
        except Exception as e:
            self._log(_texto_do_erro(e))
            self.q.put(("reabilitar", None))

    def _montar_contas(self, contas):
        for w in self.contas_box.winfo_children():
            w.destroy()
        self.vars_contas = {}
        cont = {c: 0 for c in contas}
        for p in self.pagos:
            if p["conta"] in cont:
                cont[p["conta"]] += 1
        # As colunas acompanham a largura do cartão (dono, 04/11/2026): com 3
        # fixas, nome longo de conta empurrava a 3ª coluna para fora da janela
        # e ela sumia cortada, sem barra para rolar.
        self._caixas_contas = []
        for c in contas:
            v = tk.BooleanVar(value=True)
            self.vars_contas[c] = v
            self._caixas_contas.append(ttk.Checkbutton(
                self.contas_box, text=f"{c}  ({cont[c]})", variable=v))
        self._colunas_contas = 0
        self._arrumar_contas()
        if not getattr(self, "_contas_box_ligado", False):
            self.contas_box.bind("<Configure>",
                                 lambda _e: self._arrumar_contas(), add="+")
            self._contas_box_ligado = True
        # "Marcar/Desmarcar todas" e a contagem sobem para o cabeçalho do
        # cartão: dentro da grade de contas eles disputavam a última linha com
        # as próprias contas, e mudavam de lugar conforme quantas havia.
        self.rodape_contas.limpar_links()
        self.rodape_contas.link("Marcar todas", lambda: self._todas_contas(True))
        self.rodape_contas.link("Desmarcar todas",
                                lambda: self._todas_contas(False))
        self._cont_por_conta = cont
        for v in self.vars_contas.values():
            v.trace_add("write", lambda *_a: self._contar_contas())
        self._contar_contas()

    def _arrumar_contas(self):
        """Distribui as contas no maior número de colunas que cabe na largura."""
        caixas = [w for w in getattr(self, "_caixas_contas", [])
                  if w.winfo_exists()]
        if not caixas:
            return
        largura = self.contas_box.winfo_width()
        if largura < 50:      # ainda sem geometria: o <Configure> chama de novo
            largura = self.contas_box.winfo_toplevel().winfo_width() or 1200
        espaco = 8            # padx=4 dos dois lados
        n = colunas_que_cabem([w.winfo_reqwidth() for w in caixas],
                              largura, espaco)
        if n == self._colunas_contas:
            return
        self._colunas_contas = n
        for col in range(len(caixas)):
            self.contas_box.columnconfigure(col, weight=0, minsize=0)
        for i, w in enumerate(caixas):
            w.grid(row=i // n, column=i % n, sticky="w", padx=4)

    def _todas_contas(self, marcar: bool):
        for v in self.vars_contas.values():
            v.set(marcar)

    def _contar_contas(self):
        try:
            marcadas = [c for c, v in self.vars_contas.items() if v.get()]
        except tk.TclError:
            return                       # aba fechando com o trace pendente
        pagos = sum(self._cont_por_conta.get(c, 0) for c in marcadas)
        self.rodape_contas.definir(
            texto=f"{len(marcadas)} conta(s) · {pagos} pagamento(s)"
                  + (f" · {len(self.vars_contas) - len(marcadas)} ficam de fora"
                     if len(marcadas) < len(self.vars_contas) else ""))

    # ---------------------------------------------------------------- etapa 2
    def executar(self):
        if self.worker and not self.worker.done():
            return
        # Com a cópia "Anexar (novo)" casando, esta não começa: no modo
        # central as duas têm vagas diferentes e subiriam o MESMO PDF. Sem
        # cópia registrada (`_copias`, posto por ela) ou com ela parada, nada
        # muda. A pergunta vem antes de tocar em qualquer botão.
        for copia in getattr(self, "_copias", ()):
            if self.dona_ocupada(aba=copia) is copia:
                messagebox.showwarning(
                    f"{copia.TITULO} trabalhando",
                    f"A aba {copia.TITULO} está em: "
                    f"{self.ocupado(aba=copia) or 'outra tarefa'}.\n\n"
                    f"As duas casam e anexam os mesmos comprovantes: espere a "
                    f"{copia.TITULO} terminar e clique de novo aqui.")
                return
        # TUDO que vem do formulário é lido AQUI, na thread da interface, e vai
        # por argumento para o worker. Ler `StringVar`/`BooleanVar` é falar com
        # o Tcl, e o Tcl é de quem criou a janela: da thread do navegador isso
        # trava ou erra sem hora marcada — falha intermitente, que é justamente
        # a que não aparece em teste. Vale para as caixas de conta também.
        pasta = self.v_pasta.get()
        simular = self.v_dry.get()
        if self.v_modo.get() == "lista":
            lista = self.v_lista.get()
            if not Path(lista or "").exists():
                messagebox.showerror("Erro", "Selecione a lista (.csv/.xlsx)."); return
            alvo, args = self._t_lista, (pasta, lista, simular)
        else:
            buscadas = getattr(self, "_datas_buscadas", None)
            if buscadas and buscadas != (self.v_ini.get(), self.v_fim.get()):
                self.pagos = []
                self.b2.config(state="disabled")
            if not self.pagos:
                messagebox.showerror("Erro", "Primeiro clique em \"1. Buscar pagamentos\"."); return
            contas_sel = {c for c, v in self.vars_contas.items() if v.get()}
            termos = []
            if self.v_ign.get():
                termos += config.IGNORAR_TARIFAS
            if self.v_ign_ap.get():
                termos += config.IGNORAR_APORTES
            alvo, args = self._t_auto, (contas_sel, termos, pasta, simular)
        self._parar.clear()
        self._pausa.clear()
        self.b_pause.config(text="⏸ Pausar", state="normal")
        self.b_stop.config(state="normal")
        self.b2.config(state="disabled")
        self.worker = self.submeter("Anexar — casar e anexar", alvo, *args)

    def _ler_codigos_de_barras(self, pendentes, pdfs, pasta: Path) -> None:
        """Código de barras dos PDFs e dos boletos anexados aos títulos.

        Roda na thread do navegador (a API do ERP só existe dentro da página).
        Opcional como as outras réguas: falhando, o casamento segue sem ela
        nesta rodada -- e sem código nenhum, ele é exatamente o de antes.
        """
        if self._parar.is_set():
            return

        def ler_pdf(pd):
            try:
                dados = (pasta / pd["fn"]).read_bytes()
            except OSError:
                return "", False
            return codigo_barras.texto_do_arquivo(pd["fn"], dados)

        def baixar(url):
            try:
                return self.api.baixar_anexo(url)
            except Exception:                                # noqa: BLE001
                return None

        try:
            self._log("Lendo o código de barras dos comprovantes e dos boletos...")
            n = codigo_barras.preencher(
                pendentes, pdfs, ler_pdf=ler_pdf,
                anexos_de=lambda ids: self.api.anexos_de_titulos(
                    ids, log=lambda _m: None, cancelar=self._checar_pausa),
                baixar=baixar, cancelar=self._checar_pausa,
                segundo_leitor=codigo_barras.texto_rapidocr)
            config.diag(f"codigo_barras: {n}")
            self._log(f"Código de barras: {n['pdfs_com_codigo']} de "
                      f"{n['pdfs_lidos']} PDF(s) · {n['lancamentos_com_codigo']} de "
                      f"{n['titulos_lidos']} título(s) com boleto lido.")
            if n["sem_titulo"]:
                config.diag(f"codigo_barras: {n['sem_titulo']} lançamento(s) sem "
                            "tradePayableId na lista de pagos")
                self._log(f"[aviso] {n['sem_titulo']} lançamento(s) sem o título no "
                          "ERP — o código de barras não foi conferido neles.")
        except Exception:                                    # noqa: BLE001
            config.diag("codigo_barras.preencher falhou:\n" + traceback.format_exc())
            self._log("[aviso] não li os códigos de barras — o casamento segue "
                      "sem essa regra nesta rodada.")
            for x in list(pendentes) + list(pdfs):
                x["barras"] = set()

    def _t_auto(self, contas_sel: set, termos: list, pasta_pdfs: str,
                simular: bool):
        inicio = time.time()
        self._log(f"⏱ Etapa 3 — início: {time.strftime('%H:%M:%S')}")
        self._simulando, self._nao_tentados = simular, 0
        resultados, duvidas, sem_par = [], [], []
        try:
            if not contas_sel:
                self._log("[!] Nenhuma conta marcada."); self.q.put(("reabilitar2", None)); return
            # Entre o "1. Buscar" e este clique a aba do robô pode ter fechado
            # por estar parada (`ABA_OCIOSA_SEG`, modo central): sem isto,
            # `self.api` era None. Com a sessão viva as duas chamadas não
            # custam nada; com a aba fechada, abrem outra e recapturam.
            self.garantir_sessao()
            if not self.api.capturar_credenciais(self._log):
                raise RuntimeError("Não capturei a lista de pagamentos.")
            pagos = [p for p in self.pagos if p["conta"] in contas_sel]
            if termos:
                antes = len(pagos)
                pagos = [p for p in pagos
                         if not any(t in (_norm(p["desc"]) + " | " + _norm(p["categoria"]))
                                    for t in termos)]
                self._log(f"Ignorados por tipo: {antes - len(pagos)}")
            self._log(f"{len(pagos)} pagamento(s) nas contas marcadas. Verificando anexos...")

            if pagos and not self.api.capturar_credenciais_anexos(pagos[0]["launchId"]):
                raise RuntimeError("Não capturei as credenciais de anexos.")
            self.q.put(("max", len(pagos)))
            att = self.api.verificar_anexos([p["paidId"] for p in pagos], self._log,
                                            progresso=lambda i, n: self.q.put(("prog_verif", (i, n))),
                                            cancelar=self._checar_pausa)
            if self._parar.is_set():
                self._log("⏹ Interrompido pelo usuário durante a verificação.")
                self.q.put(("reabilitar2", None))
                return
            estados = {p["paidId"]: mc_api.estado_anexo(att, p["paidId"])
                       for p in pagos}
            com = [p for p in pagos
                   if estados[p["paidId"]] == mc_api.COM_ANEXO]
            sem = [p for p in pagos
                   if estados[p["paidId"]] == mc_api.SEM_ANEXO]
            nao_verif = [p for p in pagos
                         if estados[p["paidId"]] == mc_api.NAO_VERIFICADO]
            # Não verificado entra como PENDENTE: pular é assumir que já tem
            # comprovante sem nunca ter olhado. Tentar de novo, no pior caso,
            # devolve 'ja_tinha' — barato perto de deixar sem anexo.
            pendentes = sem + nao_verif
            self._log(f"Com comprovante: {len(com)} | SEM comprovante: {len(sem)}")
            if nao_verif:
                self._log(f"[aviso] {len(nao_verif)} pagamento(s) NÃO VERIFICADOS "
                          "(a consulta de anexos falhou) — vão junto dos "
                          "pendentes por precaução.")
            self._log(f"⏱ Verificação de anexos: {_fmt_dur(time.time() - inicio)}")
            ini_anexar = time.time()

            # Fotos e PDFs de banco digital (contas PF) viram PDF no padrão
            # antes de carregar (12/11/2026). Opcional: falhando, a pasta é
            # lida como sempre foi.
            try:
                p = preparar_pf.preparar(Path(pasta_pdfs), self._log,
                                         codigos=codigo_barras.codigos_no_texto)
                if p["lidos"]:
                    self._log(f"Comprovantes de conta PF: {p['gerados']} PDF(s) no padrão "
                              f"gerado(s) de {p['lidos']} arquivo(s) · {p['repetidos']} "
                              f"repetido(s) · {p['ilegiveis']} sem valor ou data · "
                              f"leitor {p['leitores']}.")
            except Exception:                                # noqa: BLE001
                config.diag("preparar_pf falhou:\n" + traceback.format_exc())
                self._log("[aviso] não preparei as fotos de comprovante — a pasta "
                          "segue só com os PDFs no padrão.")
            pdfs = matcher.carregar_pdfs(Path(pasta_pdfs), self._log)
            self._log(f"{len(pdfs)} PDF(s) válidos na pasta.")
            # De onde saiu cada PDF e de que conta é cada lançamento: PDF de
            # outra conta não disputa (regra do dono, 14/09/2026). Não saber é
            # neutro, então uma falha aqui só desliga a regra nesta rodada.
            # Identificadores exatos (14/09/2026). O CPF/CNPJ do favorecido sai
            # do cadastro de Contatos do ERP; a OC, do overview -- lido só de
            # quem disputa PDF. Os dois são opcionais: falhando, o casamento
            # só fica sem aquela régua nesta rodada.
            documentos = {}
            try:
                documentos = self.api.listar_participantes(log=lambda _m: None)
            except Exception:                                # noqa: BLE001
                config.diag("listar_participantes falhou:\n" + traceback.format_exc())
                self._log("[aviso] não li o cadastro de Contatos — o casamento "
                          "segue sem o CPF/CNPJ de quem recebeu.")
            disputa = matcher.disputados(pendentes, pdfs)
            if disputa and not self._parar.is_set():
                try:
                    self._log(f"Lendo a OC de {len(disputa)} lançamento(s) em disputa...")
                    overviews = self.api.listar_overviews(
                        [str(pe["launchId"]) for pe in disputa], log=lambda _m: None,
                        cancelar=self._checar_pausa)
                    for pe in disputa:
                        pe["ocs_erp"] = origem.ocs_do_overview(
                            overviews.get(str(pe["launchId"])))
                except Exception:                            # noqa: BLE001
                    config.diag("listar_overviews falhou:\n" + traceback.format_exc())
                    self._log("[aviso] não li as OCs do ERP — o casamento segue "
                              "com a OC da descrição.")
            try:
                n = origem.preencher(pendentes, pdfs, Path(pasta_pdfs),
                                     documentos=documentos)
                self._log(f"Conta de origem conhecida: {n['pdfs_com_origem']} de "
                          f"{n['pdfs']} PDF(s) · {n['lancamentos_com_conta']} de "
                          f"{n['lancamentos']} lançamento(s).")
            except Exception:                                # noqa: BLE001
                config.diag("origem.preencher falhou:\n" + traceback.format_exc())
                self._log("[aviso] não deu para saber a conta de origem — "
                          "o casamento segue sem essa regra nesta rodada.")
            self._ler_codigos_de_barras(pendentes, pdfs, Path(pasta_pdfs))
            certezas, duvidas, sem_par = matcher.casar(pendentes, pdfs)
            self._log(f"Casamentos com certeza: {len(certezas)} | dúvida: {len(duvidas)} "
                      f"| sem par: {len(sem_par)}\n")

            if duvidas and not self._parar.is_set():
                self._log("Abrindo a janela para você resolver as dúvidas...")
                ev = Event()
                self._esperas.add(ev)       # fechar() precisa soltar isto
                try:
                    self.q.put(("duvidas", (duvidas, ev)))
                    while not ev.wait(timeout=0.5):
                        if self._parar.is_set():
                            break
                finally:
                    self._esperas.discard(ev)
                resolvidas = [p for p in duvidas if p["status"] == "CERTEZA"]
                if resolvidas:
                    self._log(f"{len(resolvidas)} dúvida(s) resolvida(s) por você.\n")
                    certezas += resolvidas
                    duvidas = [p for p in duvidas if p["status"] == "DUVIDA"]

            self.q.put(("max", len(certezas)))
            pasta = Path(pasta_pdfs)
            for i, pe in enumerate(certezas, 1):
                if self._checar_pausa():
                    self._log("⏹ Interrompido pelo usuário — gerando relatório "
                              "com o que já foi feito.")
                    break
                arq = pasta / pe["pdf"]
                vals = [_fmt_val(v) for v in pe.get("valores", [pe["valor"]])]
                r = anexar_um(self.mc, self.api, pe["launchId"],
                              _fmt_val(pe["valor"]), arq,
                              paid_id=pe.get("paidId"), doc=pe["doc"] or None,
                              dry_run=simular, valores=vals, log=self._log)
                pe["resultado"] = r
                resultados.append(pe)
                ok = sum(1 for x in resultados if x["resultado"] in RESULTADOS_OK)
                self.q.put(("prog", (i, ok, i - ok)))
                self._log(f"[{i}/{len(certezas)}] {_fmt_val(pe['valor'])}  {pe['pdf']}  -> {r}")

            saida = self._relatorio(resultados, duvidas, sem_par, pasta_pdfs)
            ok = sum(1 for x in resultados if x["resultado"] in RESULTADOS_OK)
            self._log(f"⏱ Anexos: {_fmt_dur(time.time() - ini_anexar)}")
            self._nao_tentados = len(certezas) - len(resultados)
            erros = len(resultados) - ok
            if simular:
                self._log("\nSIMULAÇÃO: nada foi enviado.")
            self._log(f"\nConcluído. Anexados/ok: {ok} de {len(certezas)}"
                      + (f", {erros} com erro ou não confirmado(s)" if erros else "")
                      + f". Relatório: {saida}")
            self._log(f"⏱ Etapa 3 — fim: {time.strftime('%H:%M:%S')} "
                      f"(total: {_fmt_dur(time.time() - inicio)})")
            self.q.put(("fim", (ok, len(certezas), len(duvidas), len(sem_par), saida)))
        except Exception as e:
            self._log(_texto_do_erro(e))
            self._parou_por_erro(resultados, duvidas, sem_par, pasta_pdfs)
            self.q.put(("reabilitar2", None))

    def _parou_por_erro(self, resultados, duvidas, sem_par, pasta_pdfs):
        """Exceção no meio: diz quanto já subiu e grava o relatório parcial."""
        ok = sum(1 for x in resultados if x.get("resultado") in RESULTADOS_OK)
        saida = ""
        if resultados:
            try:
                saida = self._relatorio(resultados, duvidas, sem_par, pasta_pdfs)
                self._log(f"Relatório parcial: {saida}")
            except Exception as e:                          # noqa: BLE001
                self._log("[aviso] não gravei o relatório parcial: "
                          + _texto_do_erro(e))
        self._log("Parou por erro. Confira no Mais Controle o lançamento em que "
                  "parou: o comprovante dele pode ter subido.")
        self.q.put(("parou", (ok, saida)))

    def _t_lista(self, pasta_pdfs: str, lista: str, simular: bool):
        inicio = time.time()
        self._log(f"⏱ Início: {time.strftime('%H:%M:%S')}")
        self._simulando, self._nao_tentados = simular, 0
        ok, feitos = 0, 0
        try:
            pasta_pdfs = (pasta_pdfs or "").strip() or None
            tarefas = planilha.carregar_tarefas(Path(lista),
                                                pasta_pdfs=pasta_pdfs)
            self._log(f"{len(tarefas)} linha(s) na lista. Simular={simular}")
            self.garantir_sessao()
            self.q.put(("max", len(tarefas)))
            for i, t in enumerate(tarefas, 1):
                if self._checar_pausa():
                    self._log("⏹ Interrompido pelo usuário.")
                    break
                if not t["launchId"]:
                    r = "erro:sem_link_do_lancamento"
                elif not t["valor"]:
                    r = "erro:sem_valor"
                elif t["arquivo"] is None:
                    r = "erro:pdf_nao_encontrado_na_pasta"
                else:
                    r = anexar_um(self.mc, self.api, t["launchId"], t["valor"],
                                  t["arquivo"], paid_id=t.get("paidId"),
                                  doc=t.get("doc") or None, dry_run=simular,
                                  log=self._log)
                if r in RESULTADOS_OK:
                    ok += 1
                feitos = i
                self.q.put(("prog", (i, ok, i - ok)))
                self._log(f"[{i}/{len(tarefas)}] {t['valor']}  {t['arquivo_bruto']}  -> {r}")
            self._nao_tentados = len(tarefas) - feitos
            if simular:
                self._log("\nSIMULAÇÃO: nada foi enviado.")
            self._log(f"\nConcluído: {ok}/{len(tarefas)} ok.")
            self._log(f"⏱ Fim: {time.strftime('%H:%M:%S')} — tempo total: "
                      f"{_fmt_dur(time.time() - inicio)}")
            self.q.put(("fim", (ok, len(tarefas), 0, 0, "")))
        except Exception as e:
            self._log(_texto_do_erro(e))
            self._log("Parou por erro. Confira no Mais Controle o lançamento em "
                      "que parou: o comprovante dele pode ter subido.")
            self.q.put(("parou", (ok, "")))
            self.q.put(("reabilitar2", None))

    # ---------------------------------------------------------------- saída
    def _relatorio(self, anexados, duvidas, sem_par, pasta_pdfs: str = "") -> str:
        """Escreve o Excel ao lado dos PDFs. Roda na thread do navegador, então
        a pasta chega por ARGUMENTO — lida do `v_pasta` daqui, seria tkinter
        fora da thread da interface."""
        # import tardio: só quem gera a planilha paga o openpyxl
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        wb = Workbook(); wb.remove(wb.active)
        verde = PatternFill("solid", fgColor="1B7837")
        branco = Font(bold=True, color="FFFFFF")
        H = ["Valor", "Data", "Favorecido", "Centro de custo", "Conta",
             "Descrição", "Nº doc", "OC/NF", "PDF", "Motivo/Candidatos",
             "Resultado", "Link"]

        def aba(nome, linhas):
            ws = wb.create_sheet(nome)
            for j, h in enumerate(H, 1):
                c = ws.cell(1, j, h); c.font = branco; c.fill = verde
            for i, r in enumerate(linhas, 2):
                for j, v in enumerate(r, 1):
                    ws.cell(i, j, v)
            for col, w in zip("ABCDEFGHIJKL",
                              [11, 9, 30, 32, 26, 38, 16, 14, 45, 30, 16, 58]):
                ws.column_dimensions[col].width = w
            ws.freeze_panes = "A2"

        def comuns(p):
            return [_fmt_val(p["valor"]), p["dataFull"], p.get("favorecido", ""),
                    "; ".join(p["works"]), p["conta"], p["desc"], p["doc"],
                    ", ".join(p.get("ocs") or [])]

        aba("ANEXADOS", [comuns(p) + [p["pdf"], p["motivo"],
                                      p.get("resultado", ""), LINK + p["launchId"]]
                         for p in anexados])
        aba("DUVIDA", [comuns(p) + ["", _resumo_cands(p), "", LINK + p["launchId"]]
                       for p in duvidas])
        aba("SEM PAR", [comuns(p) + ["", p.get("motivo_sem_par", ""), "",
                                     LINK + p["launchId"]]
                        for p in sem_par])
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = Path(pasta_pdfs or ".") / f"relatorio_anexos_{stamp}.xlsx"
        wb.save(out)
        return str(out).replace("\\", "/")

    # ---------------------------------------------------------------- UI pump
    def _drain(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    if getattr(self, "_ph", False):    # limpa o estado inicial
                        self.log.delete("1.0", "end"); self._ph = False
                    self.log.insert("end", val + "\n"); self.log.see("end")
                elif kind == "status":
                    self.lbl.config(text=val)
                elif kind == "max":
                    self.pb.stop()
                    self.pb.config(mode="determinate", maximum=max(val, 1), value=0)
                elif kind == "prog":
                    i, ok, err = val
                    self.barra_exec.progresso(i, int(self.pb.cget("maximum")))
                    self.lbl.config(text=f"{i} processados — {ok} ok" + (f", {err} erros" if err else ""))
                elif kind == "prog_verif":
                    i, n = val
                    self.barra_exec.progresso(i, n)
                    self.lbl.config(text=f"Verificando comprovantes já anexados: {i}/{n}")
                elif kind == "contas":
                    self.pb.stop()
                    self.pb.config(mode="determinate", value=0)
                    self._montar_contas(val)
                    self.b1.config(state="normal")
                    buscadas = getattr(self, "_datas_buscadas", None)
                    if buscadas and buscadas != (self.v_ini.get(), self.v_fim.get()):
                        self.pagos = []          # mudaram durante a busca
                        self.lbl.config(text="O período mudou — clique em "
                                             "Buscar pagamentos.")
                    else:
                        self.b2.config(state="normal")
                        self.lbl.config(text="Contas carregadas. Marque as "
                                             "desejadas e clique em Casar e anexar.")
                elif kind == "reabilitar0":
                    self.b0.config(state="normal")
                elif kind == "reabilitar":
                    self.pb.stop()
                    self.pb.config(mode="determinate", value=0)
                    self.b1.config(state="normal")
                    self.lbl.config(text="Erro ao carregar — veja o Registro.")
                elif kind == "reabilitar2":
                    self.b2.config(state="normal")
                    self.b_pause.config(text="⏸ Pausar", state="disabled")
                    self.b_stop.config(state="disabled")
                elif kind == "parou":
                    self._mostrar_parada(*val)
                elif kind == "duvidas":
                    self._janela_duvidas(*val)
                elif kind == "fim":
                    ok, tot, duv, sp, saida = val
                    self.b2.config(state="normal")
                    self.b_pause.config(text="⏸ Pausar", state="disabled")
                    self.b_stop.config(state="disabled")
                    if saida:
                        self.ultimo_relatorio = saida
                        self.b_rel.config(state="normal")
                    # Erro é o que foi tentado e não deu certo (o "Parar"
                    # deixa casados sem tentar, e esses não são erro).
                    erros = max(tot - ok - getattr(self, "_nao_tentados", 0), 0)
                    simulando = getattr(self, "_simulando", False)
                    self.barra_exec.terminou(
                        ("SIMULAÇÃO: nada foi enviado · " if simulando else "")
                        + f"Concluído: {ok}/{tot} ok"
                        + (f" | {erros} com erro" if erros else "")
                        + (f" | {duv} dúvidas, {sp} sem par" if duv or sp else ""))
                    # O "Anexados no mês" do Início sai daqui: quem contou foi
                    # esta rotina, e recontar custaria outra sessão do ERP.
                    if not simulando:
                        self._anotar(
                            "atencao" if (duv or sp or erros) else "ok",
                            f"{ok} de {tot} anexado(s)"
                            + (f" · {erros} com erro" if erros else "")
                            + (f" · {duv} em dúvida, {sp} sem par" if duv or sp
                               else ""),
                            {"anexados": ok, "pagos": tot, "duvidas": duv,
                             "sem_par": sp, "erros": erros})
                    msg = f"Anexados/ok: {ok} de {tot}"
                    if simulando:
                        msg = "SIMULAÇÃO: nada foi enviado.\n\n" + msg
                    if erros:
                        msg += (f"\nCom erro ou não confirmados: {erros} — veja "
                                "o relatório e confira no Mais Controle.")
                    if duv or sp:
                        msg += f"\nDúvidas: {duv}\nSem par: {sp}"
                    if saida:
                        msg += f"\n\nRelatório:\n{saida}"
                    messagebox.showinfo("Concluído", msg)
        except queue.Empty:
            pass
        except Exception as e:                              # noqa: BLE001
            # A bomba de UI NUNCA pode morrer: sem ela o log para de aparecer,
            # os botões nunca voltam e a aba parece travada — enquanto a thread
            # do navegador segue trabalhando. Registrar e continuar drenando é
            # sempre melhor do que deixar a interface muda.
            config.diag(f"_drain (Anexar) falhou: {e!r}")
        finally:
            self.after(150, self._drain)

    def _anotar(self, resultado: str, detalhe: str, numeros: dict) -> None:
        widgets.registrar_atividade(self.ATIVIDADE, "Casar e anexar", resultado,
                                    detalhe, numeros)

    def _mostrar_parada(self, ok: int, saida: str) -> None:
        self.pb.stop()
        self.pb.config(mode="determinate", value=0)
        simulando = getattr(self, "_simulando", False)
        frase = ("SIMULAÇÃO: nada foi enviado · parou por erro" if simulando
                 else f"Parou por erro, {ok} já anexado(s)")
        self.lbl.config(text=frase + " — veja o Registro.")
        if saida:
            self.ultimo_relatorio = saida
            self.b_rel.config(state="normal")
        if not simulando:
            self._anotar("erro", frase, {"anexados": ok})
        messagebox.showwarning("Parou por erro", frase + "."
                               + (f"\n\nRelatório parcial:\n{saida}" if saida else ""))

    def fechar(self):
        """Fecha o navegador e a thread de trabalho (chamar ao sair do app).

        A ORDEM importa. A thread do navegador pode estar parada esperando
        gente: pausada, ou dentro da janela de dúvidas (que bloqueia em
        `ev.wait()` até alguém responder). Fechar o Chrome primeiro deixaria
        essa thread presa para sempre e o processo não morreria — a janela
        some e o app fica de fundo, segurando o perfil do Chrome."""
        self._encerrando = True       # o pulso não pode mais usar o executor
        # 1) solta quem está esperando
        try:
            self._parar.set()
            self._pausa.clear()
        except Exception:
            pass
        for ev in list(getattr(self, "_esperas", ())):
            try:
                ev.set()
            except Exception:
                pass
        for filho in list(self.winfo_children()):
            if isinstance(filho, tk.Toplevel):
                try:
                    filho.grab_release()
                    filho.destroy()
                except Exception:
                    pass

        # 2) fecha o navegador na thread dele (exigência do Playwright)
        try:
            if self.mc:
                self.exec.submit(self.mc.__exit__, None, None, None).result(timeout=8)
                self.mc = None
        except Exception as e:
            config.diag(f"fechar(): o Chrome não fechou limpo: {e!r}")
        # 2b) MODO CENTRAL: cada vaga fecha o SEU cliente na thread dela. O
        # `__exit__` do `MCClient` central fecha só a aba dele — o Chrome
        # central é de todos e fica de pé. As vagas saem da lista sob a trava
        # ANTES de fechar: um `submeter` que chegasse agora criaria vaga nova
        # em vez de cair num executor desligado.
        with self._trava_das_vagas():
            vagas = list(getattr(self, "_vagas", {}).values())
            self._vagas = {}
        for vaga in vagas:
            try:
                if vaga.mc is not None:
                    vaga.executor.submit(vaga.mc.__exit__, None, None, None
                                         ).result(timeout=8)
                    vaga.mc = None
                    vaga.api = None
            except Exception as e:
                config.diag(f"fechar(): a aba de {type(vaga.dona).__name__} "
                            f"não fechou limpa: {e!r}")
            try:
                vaga.executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        # 3) último recurso: descarta o que ainda estiver na fila
        try:
            self.exec.shutdown(wait=False, cancel_futures=True)
        except TypeError:                    # Python < 3.9
            self.exec.shutdown(wait=False)
        except Exception:
            pass


def main():
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)   # texto nítido em telas HiDPI
    except Exception:
        pass
    root = tk.Tk()
    root.title("Anexar Comprovantes — Mais Controle")
    try:
        root.state("zoomed")            # janela ocupando a tela (Windows)
    except tk.TclError:
        root.geometry("1100x720")
    try:
        import sv_ttk                   # tema moderno (visual Windows 11)
        sv_ttk.set_theme("light")
    except Exception:
        pass
    app = AnexarFrame(root)
    app.pack(fill="both", expand=True)

    def _sair():
        app.fechar()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", _sair)
    root.mainloop()


if __name__ == "__main__":
    main()
