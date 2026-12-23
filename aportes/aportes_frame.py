# -*- coding: utf-8 -*-
"""
Aba "Aportes": lança aportes e distribuições direto no Mais Controle.

Compartilha o navegador e a thread do AnexarFrame — o Playwright síncrono só
aceita uma thread, e abrir um segundo Chrome significaria um segundo login.
É o mesmo arranjo que a Conferência já usa.
"""
from __future__ import annotations

import datetime
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk


from . import cadastros
from . import dados as cadastro
from . import novo_cadastro
from . import rateio_subconta
from . import regras
from .mc_catalogos import Catalogos, ErpRecusou
from .mc_lancamentos import criar_pagamento, criar_recebimento, ErroLancamento
from . import erp_sessao
from .erp_sessao import ouvinte
from .regras import (Operacao, expandir, ler_valor_brl,
                     numero_subconta)

import util
import widgets

#: A medida de layout que segue a fonte. `px(14)` são "os 14 px de quem
#: desenhou esta tela a 100%", ditos na escala de hoje — a 150% saem 21, e
#: a 100% saem os mesmos 14. Ver o bloco do `px` no `widgets.py`.
px = widgets.px

CampoData = widgets.CampoData

URL_PAGAMENTOS = "https://acessar.maiscontroleerp.com.br/#/payable-installments"


def _erro_do_playwright(e: BaseException) -> bool:
    """O Playwright parou ou a página fechou ("Event loop is closed!", "Target
    page, context or browser has been closed"). Pelo módulo da classe, como o
    `widgets.explicar_erro`: importar o playwright aqui só para o isinstance
    puxaria o navegador para a importação da aba."""
    return any(c.__module__.split(".")[0] == "playwright"
               for c in type(e).__mro__)


def _pagina_fechada(pagina) -> bool:
    """A pessoa fechou só a aba do robô: o `MCClient` pode continuar apontando
    para ela, e a identidade sozinha não acusa. Dublê sem `is_closed` conta
    como aberta; página que nem responde, como fechada."""
    fechada = getattr(pagina, "is_closed", None)
    if fechada is None:
        return False
    try:
        return bool(fechada())
    except Exception:                                       # noqa: BLE001
        return True


def assinatura(item: dict) -> tuple:
    """O que um lançamento É, e não onde ele está na lista: tipo, conta,
    centro de custo, participante e valor.

    `criados`/`incertos` marcam a POSIÇÃO do item no `expandir`. Se o rateio
    mudar entre duas tentativas (o "Atualizar contas" relê as subcontas sem
    perguntar nada), a mesma posição passa a querer dizer outro par — e o
    Lançar pularia um lançamento que nunca entrou e criaria outro em dobro.
    Guardada a assinatura junto com a marca, dá para ver que mudou."""
    if item.get("tipo_lancamento") == "pagamento":
        conta, participante = item.get("conta_pagadora"), item.get("favorecido")
    else:
        conta, participante = item.get("conta_recebedora"), item.get("cliente")
    return (item.get("tipo_lancamento"), conta, item.get("obra"), participante,
            item.get("valor"))


class AutenticacaoNaoCapturada(RuntimeError):
    """A página não fez as chamadas de que a captura da autenticação precisa —
    em geral porque a sessão caiu e ela foi para a tela de login."""


class AportesFrame(ttk.Frame):
    def __init__(self, master, anexar_frame):
        super().__init__(master, padding=12)
        self.anx = anexar_frame          # dono do navegador e da thread
        # Mesma bomba de UI das outras cinco abas: a thread do navegador só
        # empilha aqui e QUEM mexe no Tk é o _drain, na thread da interface.
        # Escrever no Text direto da thread do navegador travava a aba.
        self.q = queue.Queue()
        self._recarga_pendente = False
        self.operacoes: list[Operacao] = []
        # Para cada operação, os ÍNDICES dos lançamentos que já entraram no ERP.
        # Sem isso, tentar de novo depois de uma falha parcial recria o que deu
        # certo — e aporte duplicado é dinheiro duplicado, desfeito à mão.
        self.criados: list[set[int]] = []
        # Os que podem ter entrado: o navegador caiu no meio do `criar_*`, e o
        # POST pode ou não ter chegado ao ERP. Não se relançam — relançar um
        # que entrou é aporte em dobro —, e a operação fica na lista até a
        # pessoa conferir no Mais Controle.
        self.incertos: list[set[int]] = []
        # Para cada posição marcada em `criados` ou `incertos`, a `assinatura`
        # do lançamento no momento da marca. A operação cujo `expandir` não
        # bate mais com elas é recusada (`_marcas_conferem`).
        self.assinaturas: list[dict[int, tuple]] = []
        self.catalogos: Catalogos | None = None
        self._cabecalhos: dict = {}

        self.entidades = cadastro.carregar_contas()
        self.subcontas = cadastro.carregar_subcontas()
        self.obra_padrao = cadastro.config_obra_padrao()

        self._montar()
        self._recarregar_listas()
        self.after(150, self._drain)

    # ------------------------------------------------------------ interface
    def _montar(self):
        PADX = px(widgets.PADX)

        cab = widgets.Cabecalho(
            self, "Aportes e Distribuições",
            "Lança direto no Mais Controle — sem planilha, sem importação.",
            trilha="Comprovantes  ›  Aportes")
        cab.pack(fill="x", padx=PADX, pady=px((16, 12)))
        # O meio da tela rola quando não cabe (ver `widgets.AreaRolavel`).
        corpo = widgets.AreaRolavel(self)
        # Os três de conferir/cadastrar numa 2ª linha, embaixo do apoio; no
        # alto à direita fica só o verde. Os quatro lado a lado passavam da
        # largura a 1280 px e o "Lançar no Mais Controle" saía cortado — o
        # botão que manda dinheiro para o ERP era justamente o que sumia.
        cab.rodape.pack(anchor="w", pady=px((8, 0)))
        self.b_conferir = widgets.Botao(cab.rodape, "Conferir cadastro",
                                        papel="passo", command=self._conferir)
        self.b_conferir.pack(side="left", padx=px((0, 8)))
        # Obra nova no ERP = alguém que manda e uma conta que recebe aporte.
        # Antes era SQL no painel; ver `novo_cadastro.py`.
        # Ver e corrigir a lista de Pagou/Recebeu sem o painel; ver
        # `cadastros.py`.
        self.b_cad = widgets.Botao(cab.rodape, "Cadastros", papel="passo",
                                   command=self._cadastros)
        self.b_cad.pack(side="left", padx=px((0, 8)))
        self.b_novo = widgets.Botao(cab.rodape, "+  Novo cadastro",
                                    papel="passo", command=self._novo_cadastro)
        self.b_novo.pack(side="left")
        self.b_lancar = widgets.Botao(cab.acoes, "Lançar no Mais Controle",
                                      papel="acao", command=self._lancar)
        self.b_lancar.pack(side="left")

        form = widgets.Cartao(corpo, "Novo lançamento", 1)
        form.pack(fill="x", padx=PADX, pady=px((0, 12)))

        # Rótulo EM CIMA de cada campo, e não ao lado: com o rótulo à esquerda
        # cada linha do formulário começava numa coluna diferente (a largura do
        # rótulo mandava), e "Data", "Pagou" e "Tipo" nunca se alinhavam.
        linha1 = ttk.Frame(form)
        linha1.pack(fill="x")
        self.var_data = tk.StringVar(value=f"{datetime.date.today():%d/%m/%Y}")
        widgets.Campo(linha1, "Data", lambda p: CampoData(p, self.var_data)
                      ).pack(side="left", padx=px((0, 16)))
        self.var_valor = tk.StringVar()
        widgets.Campo(linha1, "Valor R$",
                      lambda p: ttk.Entry(p, textvariable=self.var_valor,
                                          width=14)).pack(side="left")

        # São ~19 contas e ~440 participantes: rolar a lista até achar
        # "EMPRESA X - SUBCONTA 11111-1" é trabalho que a máquina
        # faz melhor. Digitar no PRÓPRIO campo filtra a lista dele.
        linha2 = ttk.Frame(form)
        linha2.pack(fill="x", pady=px((12, 0)))
        campo_pag = widgets.Campo(
            linha2, "Pagou", lambda p: widgets.ComboBusca(p, width=38))
        campo_pag.pack(side="left", padx=px((0, 16)))
        self.cb_pagador = campo_pag.widget
        self.cb_pagador.bind("<<ComboboxSelected>>", self._pagador_escolhido,
                             add="+")
        self.cb_pagador.bind("<FocusOut>", self._pagador_escolhido, add="+")
        campo_rec = widgets.Campo(
            linha2, "Recebeu", lambda p: widgets.ComboBusca(p, width=38))
        campo_rec.pack(side="left")
        self.cb_recebedor = campo_rec.widget
        # Escolher Recebeu também preenche o "Lançar" (`_aplicar_modo_padrao`);
        # o Pagou chega lá pelo `_pagador_escolhido`.
        self.cb_recebedor.bind("<<ComboboxSelected>>",
                               self._aplicar_modo_padrao, add="+")
        self.cb_recebedor.bind("<FocusOut>", self._aplicar_modo_padrao,
                               add="+")
        #: O par (Pagou, Recebeu) para o qual o padrão do "Lançar" já foi
        #: aplicado: enquanto ele não muda, o padrão não roda de novo.
        self._partes_do_modo = None
        #: O último valor que o PROGRAMA pôs no "Lançar" (`_por_modo`), e se
        #: o dono já o trocou à mão — daí em diante o padrão só avisa.
        self._modo_aplicado = None
        self._modo_manual = False

        linha3 = ttk.Frame(form)
        linha3.pack(fill="x", pady=px((12, 0)))
        for rotulo, atributo, largura, valores in (
                ("Tipo", "cb_tipo", 22, cadastro.TIPOS),
                ("Lançar", "cb_modo", 24, cadastro.MODOS),
                ("Forma", "cb_forma", 20, cadastro.FORMAS)):
            campo = widgets.Campo(linha3, rotulo, lambda p, l=largura, v=valores:
                                  ttk.Combobox(p, state="readonly", width=l,
                                               values=v))
            campo.pack(side="left", padx=px((0, 16)))
            campo.widget.current(0)
            setattr(self, atributo, campo.widget)
        self._modo_aplicado = self.cb_modo.get()
        # Escolha do dono no "Lançar" (o `set` do programa não dispara isto).
        self.cb_modo.bind("<<ComboboxSelected>>",
                          lambda _e: setattr(self, "_modo_manual", True), add="+")

        # A quebra cabe no cartão a 1280 px com o Windows a 125% (largura útil
        # de ~680 a 100%, a mesma conta de tests/test_layout_1280.py): a
        # px(760) a linha passava da borda e saía cortada.
        ttk.Label(form, style="Tenue.TLabel", wraplength=px(680),
                  justify="left",
                  text="Em Pagou e Recebeu, comece a digitar e a lista mostra o "
                       "que contém as letras — sem acento e por pedaço do nome "
                       "(\"111\", \"fulan\"). ↑↓ andam, Enter escolhe, Esc fecha."
                  ).pack(anchor="w", pady=px((10, 0)))

        # É esta que o Enter dispara, e não "Lançar no Mais Controle": num
        # formulário que monta uma lista, Enter fecha a LINHA. Mandar dinheiro
        # para o ERP continua exigindo o clique nos botões do alto.
        self.acao_enter = widgets.Botao(form, "+   Adicionar à lista",
                                        papel="passo", command=self._adicionar)
        self.acao_enter.pack(anchor="w", pady=px((12, 0)))

        lista = widgets.Cartao(corpo, "A lançar", 2)
        lista.pack(fill="both", expand=True, padx=PADX, pady=px((0, 12)))
        self.rodape = widgets.RodapeTabela(lista.acoes)
        self.rodape.pack()
        self.rodape.link("Remover selecionado", self._remover)
        self.rodape.link("Limpar tudo", self._limpar)
        grade = ttk.Frame(lista)
        grade.pack(fill="both", expand=True)
        self.tabela = ttk.Treeview(grade, columns=("op",), show="headings",
                                   height=7)
        self.tabela.heading("op", text="OPERAÇÃO")
        self.tabela.column("op", width=760, anchor="w")
        widgets.estilo_tabela(self.tabela)
        self.tabela.pack(fill="both", expand=True, side="left")
        ttk.Scrollbar(grade, orient="vertical", command=self.tabela.yview
                      ).pack(side="right", fill="y")
        # O total continua existindo, agora no rodapé do cartão — que é onde
        # ele fica em todas as outras telas desde o redesenho.
        self.lbl_total = self.rodape.resumo

        # O Registro ganhou cartão, como nas outras abas: é o cartão que
        # leva a alça, o "Ampliar" e o "Copiar" (ver `registro_elastico`).
        self.reg = widgets.Cartao(self, "Registro", padding=(12, 10))
        self.reg.pack(fill="x", padx=PADX, pady=px((0, 12)))
        self.texto = tk.Text(self.reg, wrap="word", relief="flat",
                             borderwidth=0, highlightthickness=0)
        self.texto.pack(fill="both", expand=True)
        widgets.estilo_log(self.texto)
        widgets.registro_elastico(self.reg, self.texto)
        corpo.encaixar(self.reg)

    def _pagador_escolhido(self, _ev=None):
        """Escolheu "INVESTIDOR SUBCONTA 00000-0" em Pagou: o tipo vira
        "Aporte de Investidor", o modo "Só recebimento", e Recebeu, a conta
        dessa subconta — os três únicos valores que esse pagador aceita."""
        numero = numero_subconta(self.cb_pagador.get().strip(), self.subcontas)
        if numero is None:
            # Saiu de um investidor para outro pagador: o tipo que ele pôs
            # não gruda — "Aporte de Investidor" com empresa da casa deixaria
            # a saída dela fora do ERP.
            if self.cb_tipo.get() == regras.TIPO_INVESTIDOR:
                self.cb_tipo.set(cadastro.TIPOS[0])
                AportesFrame._por_modo(self, cadastro.MODOS[0])
                # O padrão reaplica: o "Lançar" do investidor era forçado, e o
                # par de TEXTO pode não ter mudado (só o tipo). A escolha à mão
                # feita com o investidor em Pagou não vale para o pagador novo
                # (o validar do investidor só aceitava "Só recebimento").
                self._partes_do_modo = None
                self._modo_manual = False
            self._aplicar_modo_padrao()
            return
        self.cb_tipo.set(regras.TIPO_INVESTIDOR)
        # O mesmo que `regras.modo_padrao` dá para investidor de subconta; aqui
        # é FORÇADO (o validar não aceita outro), mesmo sem Pagou mudar — e
        # passa por cima da escolha do dono, que deixa de valer.
        AportesFrame._por_modo(self, "Só recebimento")
        self._modo_manual = False
        # Só com UM candidato pelo número exato; dois ou nenhum, a pessoa
        # escolhe — chute aqui seria aporte na conta errada.
        candidatos = [nome for nome, dados in self.entidades.items()
                      if regras.e_da_subconta(nome, dados, numero)]
        if len(candidatos) == 1:
            self.cb_recebedor.set(candidatos[0])
        self._aplicar_modo_padrao()

    def _por_modo(self, modo: str) -> None:
        """O PROGRAMA põe o "Lançar" — e anota, para não confundir com o dono."""
        self.cb_modo.set(modo)
        self._modo_aplicado = modo

    def _aplicar_modo_padrao(self, _ev=None):
        """Escolheu (ou saiu de) Pagou/Recebeu: o "Lançar" vira o padrão de
        `regras.modo_padrao` — PF sem conta pagando, "Só recebimento";
        recebendo, "Só pagamento"; os dois com conta, os dois lançamentos.

        Só quando o PAR mudou desde a última vez. **Depois que o dono troca o
        "Lançar" à mão, o padrão nunca mais o sobrescreve** (revisão de
        22/10), nem com par novo: só escreve no Registro qual seria. Os dois
        sem conta (ou um lado ainda incompleto): não mexe; o validar avisa."""
        atual = self.cb_modo.get()
        aplicado = getattr(self, "_modo_aplicado", None)
        if aplicado is not None and atual != aplicado:
            self._modo_manual = True
        partes = (self.cb_pagador.get().strip(),
                  self.cb_recebedor.get().strip())
        if partes == getattr(self, "_partes_do_modo", None):
            return
        self._partes_do_modo = partes
        modo = regras.modo_padrao(
            regras.pagador_canonico(partes[0], self.subcontas), partes[1],
            self.entidades, self.subcontas)
        if modo is None:
            return
        if getattr(self, "_modo_manual", False):
            if atual != modo:
                self._log(f"Confira o Lançar: ficou '{atual}' (o padrão para "
                          f"este par seria '{modo}').")
            return
        AportesFrame._por_modo(self, modo)

    def _acompanhar_par(self, antes: tuple, voltou: bool) -> None:
        """Pagou/Recebeu voltaram aos MESMOS cadastros com outro texto (renome
        do cadastro, rótulo novo do rateio): não é par novo — o par do
        "Lançar" acompanha, e o padrão não roda por causa disso. O que não
        voltou (caiu no 1º nome da lista) é par novo de verdade."""
        if voltou and getattr(self, "_partes_do_modo", None) == antes:
            self._partes_do_modo = (self.cb_pagador.get().strip(),
                                    self.cb_recebedor.get().strip())

    def _recarregar_listas(self):
        nomes = list(self.entidades)
        pagadores = nomes + [regras.rotulo_investidor(n, dados)
                             for n, dados in self.subcontas.items()
                             if not n.startswith("_")]
        # Quem guarda a lista completa é o próprio combo: é dela que ele parte
        # a cada tecla, senão um filtro comeria o resultado do anterior.
        self.cb_pagador.definir_valores(pagadores)
        self.cb_recebedor.definir_valores(nomes)
        if pagadores:
            self.cb_pagador.current(0)
        if len(nomes) > 1:
            self.cb_recebedor.current(1)
        if not nomes:
            self._log("Nenhuma conta cadastrada. Crie o arquivo contas.csv "
                      f"em {cadastro.ARQUIVO_CONTAS}")

    def _log(self, msg=""):
        """Pode ser chamado de QUALQUER thread: só enfileira."""
        self.q.put(str(msg))

    def _drain(self):
        try:
            while True:
                msg = self.q.get_nowait()
                self.texto.insert("end", f"{msg}\n")
                self.texto.see("end")
        except queue.Empty:
            pass
        except Exception:
            pass                     # a bomba de UI nunca pode morrer
        try:
            # Recarga que ficou esperando o comando terminar: o `_drain` roda
            # na thread do Tk e é o único laço que vê o fim de QUALQUER comando
            # desta aba (conferir, lançar, novo cadastro).
            if self._recarga_pendente and self.anx.dona_ocupada(aba=self) is not self:
                self._recarga_pendente = False
                self._recarregar_cadastros()
        except Exception:
            pass                     # a bomba de UI nunca pode morrer
        finally:
            self.after(150, self._drain)

    def aplicar_cores(self, escuro: bool):
        try:
            widgets.estilo_log(self.texto, escuro)
        except tk.TclError:
            pass

    # ------------------------------------------------------------- lista
    def _adicionar(self):
        try:
            data = datetime.datetime.strptime(self.var_data.get().strip(),
                                              "%d/%m/%Y").date()
        except ValueError:
            messagebox.showwarning("Data", "Use o formato dd/mm/aaaa.")
            return
        try:
            # Decimal, não float: este número vira lançamento no ERP. Ponto
            # sem vírgula é RECUSADO (ver `regras.ler_valor_brl`): apagar todo
            # ponto fazia "1500.50" virar R$ 150.050,00.
            valor = ler_valor_brl(self.var_valor.get())
        except ValueError as e:
            messagebox.showwarning("Valor", str(e))
            return

        op = Operacao(data=data,
                      pagador=regras.pagador_canonico(self.cb_pagador.get(),
                                                      self.subcontas),
                      recebedor=self.cb_recebedor.get(), valor=valor,
                      tipo=self.cb_tipo.get(), modo=self.cb_modo.get(),
                      forma=self.cb_forma.get())
        erros = op.validar(self.entidades, self.subcontas)
        if erros:
            messagebox.showwarning("Não dá para lançar assim", "\n".join(erros))
            return
        if self._lista_travada():
            return
        self._acrescentar(op)
        self.var_valor.set("")
        self._atualizar_total()
        self._recomecar_modo()

    def _recomecar_modo(self) -> None:
        """Depois de "Adicionar à lista" o formulário recomeça: o "Lançar"
        trocado à mão valeu para AQUELA operação, e o padrão volta a valer
        (já para o par que ficou nos campos)."""
        self._modo_manual = False
        self._modo_aplicado = self.cb_modo.get()
        self._partes_do_modo = None
        self._aplicar_modo_padrao()

    def _acrescentar(self, op) -> None:
        """Uma operação no fim da lista, com as quatro listas de posição
        juntas (`operacoes`, `criados`, `incertos`, `assinaturas`): o Lançar
        marca pela POSIÇÃO, e uma lista a menos desalinharia as marcas."""
        self.operacoes.append(op)
        self.criados.append(set())
        self.incertos.append(set())
        self.assinaturas.append({})
        self.tabela.insert("", "end", values=(op.resumo(),))

    def receber_operacoes(self, ops) -> list[tuple[int, str]]:
        """Operações vindas de outra aba (hoje, "Pagamentos do dia") entram na
        lista "A lançar" como se tivessem sido digitadas aqui — e só vão ao ERP
        no "Lançar no Mais Controle", depois de conferidas. Devolve
        [(índice, motivo)] das RECUSADAS.

        Duas recusas que o formulário não tem: a lista travada (o Lançar marca
        por POSIÇÃO) e a operação IGUAL a uma que já está na lista — mandar duas
        vezes da outra aba é clique repetido, não dois aportes."""
        if self._lista_travada():
            return [(i, "a aba Aportes está trabalhando — espere e mande de novo")
                    for i in range(len(ops))]
        recusas = []
        for i, op in enumerate(ops):
            if op in self.operacoes:
                recusas.append((i, "já está na lista A lançar"))
                continue
            erros = op.validar(self.entidades, self.subcontas)
            if erros:
                recusas.append((i, "; ".join(erros)))
                continue
            self._acrescentar(op)
        self._atualizar_total()
        return recusas

    def _lista_travada(self) -> bool:
        """Com um comando desta aba no navegador, a lista não muda: o Lançar
        marca `criados`/`incertos` pela POSIÇÃO de cada operação no plano que
        montou, e tirar uma do meio faria a marca cair na vizinha — a que foi
        criada ficaria sem marca (e seria criada de novo) e a vizinha pularia
        um lançamento que nunca entrou."""
        if self.anx.dona_ocupada(aba=self) is not self:
            return False
        messagebox.showinfo("Aportes", "Espere o comando atual terminar para "
                                       "mexer na lista.")
        return True

    def _remover(self):
        if self._lista_travada():
            return
        # De trás para frente: apagar pelo índice desloca os seguintes.
        for item in sorted(self.tabela.selection(),
                           key=self.tabela.index, reverse=True):
            indice = self.tabela.index(item)
            self.tabela.delete(item)
            del self.operacoes[indice]
            del self.criados[indice]
            del self.incertos[indice]
            del self.assinaturas[indice]
        self._atualizar_total()

    def _limpar(self):
        if self._lista_travada():
            return
        self.tabela.delete(*self.tabela.get_children())
        self.operacoes.clear()
        self.criados.clear()
        self.incertos.clear()
        self.assinaturas.clear()
        self._atualizar_total()

    def _retirar_concluidas(self):
        """Tira da fila as operações cujos lançamentos TODOS entraram no ERP.

        Roda na thread da interface. O que falhou fica para nova tentativa; o
        que já foi criado sai da lista, senão o próximo clique em Lançar
        recriaria o mesmo aporte."""
        sobrou_ops, sobrou_criados, sobrou_incertos, sobrou_assin = [], [], [], []
        concluidas = recusadas = 0
        for i_op, (op, feitos, incertos, assin) in enumerate(zip(
                self.operacoes, self.criados, self.incertos, self.assinaturas)):
            itens = expandir(op, self.entidades, self.subcontas,
                             self.obra_padrao)
            total = len(itens)
            conferem = self._marcas_conferem(i_op, itens)
            # Incerto não conta como feito: a operação fica à vista até conferir.
            # Só as posições que existem no rateio de agora contam, e só se o
            # que está nelas ainda for o que foi marcado.
            if (total and len({i for i in feitos if i < total}) >= total
                    and not incertos and conferem):
                concluidas += 1
                continue
            recusadas += not conferem
            sobrou_ops.append(op)
            sobrou_criados.append(feitos)
            sobrou_incertos.append(incertos)
            sobrou_assin.append(assin)

        if concluidas:
            self.operacoes[:] = sobrou_ops
            self.criados[:] = sobrou_criados
            self.incertos[:] = sobrou_incertos
            self.assinaturas[:] = sobrou_assin
            self.tabela.delete(*self.tabela.get_children())
            for op in self.operacoes:
                self.tabela.insert("", "end", values=(op.resumo(),))
            self._atualizar_total()
            self._log(f"{concluidas} operação(ões) concluída(s) saíram da lista.")
        if recusadas:
            # Dizer "nada foi criado" aqui faria tirar e incluir de novo a
            # operação — e o que entrou dela entraria outra vez.
            self._log(f"{recusadas} operação(ões) da lista têm parte JÁ no Mais "
                      "Controle e o rateio mudou: Confira no Mais Controle o "
                      "que entrou antes de qualquer coisa — Lançar não as "
                      "repete.")
        elif self.operacoes:
            self._log("O que sobrou ainda NÃO foi criado — corrija o cadastro e "
                      "clique em Lançar de novo; o que já entrou será pulado.")

    def _atualizar_total(self):
        total = sum(o.valor for o in self.operacoes)
        # Conta os lançamentos que realmente vão para o ERP: uma operação pode
        # virar dois, e o rateio vira vários. É esse número que tem que bater
        # com o que aparece no Mais Controle depois.
        n = sum(len(expandir(o, self.entidades, self.subcontas,
                             self.obra_padrao)) for o in self.operacoes)
        self.lbl_total.configure(
            text=f"{len(self.operacoes)} operação(ões) · {n} lançamento(s) · "
                 f"{widgets.brl(total)}")

    # --------------------------------------------------------- Mais Controle
    def _preparar_sessao(self, recarregar: bool = False):
        """Roda NA THREAD do navegador. Garante login e catálogos.

        Os cadastros são lidos UMA vez por sessão. Reler a cada botão custava
        centenas de idas ao servidor (são ~440 participantes) e era o que
        deixava a tela parada — os cadastros não mudam no meio do trabalho.

        **Leitura pela metade nunca fica guardada** (06/10/2026). O ERP aceita
        UMA sessão por usuário, e um login feito por fora — o do próprio app na
        abertura, no "Atualizar contas" ou na coleta dos saldos — cancela o
        token curto do legacy-api do Chrome, enquanto o JWT do prod-erp-api
        continua valendo. A leitura vinha com contas e participantes e parava
        num 401 nas categorias; o objeto já estava em `self.catalogos`, então o
        "Lançar" seguinte usava categorias e naturezas VAZIAS e acusava
        "Nada parecido no cadastro" para cadastros que existiam. Agora a leitura
        só é guardada inteira, e o 401 do legado leva a UM novo login e UMA
        releitura — o `garantir_login` recarrega a página, que cai no login
        quando o token foi cancelado (provado ao vivo, ver
        tests/test_aportes_cadastro_401.py).

        **A leitura vale enquanto a página dela for a página viva** (09/10/2026).
        Outra aba achou o Chrome fechado e o reabriu; os catálogos guardados
        ainda falavam com a página do Playwright ANTIGO, e o "Lançar" morreu
        com "Event loop is closed!" no primeiro `evaluate` — erro do
        Playwright, não `ErpRecusou`, então o caminho do 401 nem entrava. Agora
        página trocada é leitura vencida, e erro do Playwright durante a
        leitura pede a sessão de novo (que reabre o navegador) e lê UMA vez
        mais (tests/test_aportes_navegador_reiniciado.py)."""
        api = self.anx.garantir_sessao(self._log)
        if self.catalogos is not None and not recarregar:
            pagina = getattr(self.catalogos, "pagina", None)
            if pagina is self.anx.mc.page and not _pagina_fechada(pagina):
                return
            self._log("O Chrome do app foi reaberto desde a última leitura — "
                      "relendo os cadastros do Mais Controle...")
        self.catalogos = None
        try:
            catalogos = self._ler_cadastros()
        except (ErpRecusou, AutenticacaoNaoCapturada) as e:
            # As duas caras da MESMA situação — a sessão do Chrome cancelada por
            # um login feito por fora: com o token velho ainda guardado, a
            # leitura toma 401; sem ele, a página recarregada cai no login e
            # nem faz as chamadas que a captura espera (visto ao vivo em
            # 06/10/2026, depois do primeiro conserto). Outra recusa sobe.
            if isinstance(e, ErpRecusou) and e.status != 401:
                raise
            self._log("A sessão do Chrome no Mais Controle caiu (houve outro "
                      "login no ERP) — entrando de novo e relendo os "
                      "cadastros...")
            if not self.anx.mc.garantir_login():
                raise
            catalogos = self._ler_cadastros()
        except Exception as e:                              # noqa: BLE001
            if not _erro_do_playwright(e):
                raise
            self._log("O Chrome do app parou no meio da leitura — abrindo de "
                      "novo e relendo os cadastros...")
            api = self.anx.garantir_sessao(self._log)
            catalogos = self._ler_cadastros()
        self.catalogos = catalogos
        self._carregar_obras(api)

    def _ler_cadastros(self) -> Catalogos:
        """Captura a autenticação da página e lê os cadastros. Levanta se não
        der — e não grava nada em `self.catalogos`: quem decide é
        `_preparar_sessao`.

        A captura começa SEM o token velho dos hosts de cadastro. A espera
        termina quando todos estão capturados, e com o de antes ainda no
        dicionário ela terminava na hora — a releitura depois de um novo login
        usaria o mesmo token cancelado que provocou o 401."""
        for host in erp_sessao.HOSTS_CADASTRO:
            self._cabecalhos.pop(host, None)
        pagina = self.anx.mc.page
        alvos = erp_sessao.HOSTS_CADASTRO

        # A página é COMPARTILHADA com as outras abas: dizer que vamos navegar
        # evita a surpresa de ver o Chrome sair da tela onde estava.
        self._log("Passando pela tela de Pagamentos para o ERP autenticar os "
                  "serviços de cadastro...")

        ao_requisitar = ouvinte(self._cabecalhos)
        pagina.on("request", ao_requisitar)
        try:
            # `goto` para a MESMA URL não dispara requisição nenhuma: o ERP é
            # single-spa e trocar só o "#" é navegação de cliente. Como as
            # outras abas deixam o Chrome justamente nesta tela, o listener
            # ficava 15 s esperando chamadas que nunca sairiam — e a aba
            # morria com "não consegui a autenticação" logo depois de você ter
            # usado o Anexar. Recarregar força o bootstrap e as chamadas saem.
            # A tela de UM lançamento também tem "payable-installments" no
            # endereço, e recarregar ELA não dispara as chamadas de cadastro.
            # Como a busca das obras abre um lançamento para capturar o outro
            # back-end, a página costuma ficar parada justamente ali.
            if erp_sessao.na_lista_de_pagamentos(pagina.url):
                pagina.reload(wait_until="domcontentloaded")
            else:
                pagina.goto(URL_PAGAMENTOS, wait_until="domcontentloaded")
            # Espera TODOS os hosts de cadastro, e não só o primeiro:
            # normalmente chegam em 1 ou 2 segundos. Sair na primeira captura
            # era o que deixava o legacy-api de fora.
            for _ in range(60):
                if all(a in self._cabecalhos for a in alvos):
                    break
                pagina.wait_for_timeout(250)
        finally:
            # Sem remover, o listener segue pendurado na página compartilhada e
            # roda em TODA requisição das outras abas, para sempre.
            try:
                pagina.remove_listener("request", ao_requisitar)
            except Exception:
                pass

        faltando = [a for a in alvos if a not in self._cabecalhos]
        if faltando:
            # Parar aqui, e não seguir com metade: sem o legacy-api o cadastro
            # vem pela metade (401 nas categorias) E o lançamento morre depois
            # em "não achei o usuário responsável", que não diz o que houve.
            raise AutenticacaoNaoCapturada(
                "não consegui a autenticação de " + ", ".join(faltando) + ".\n"
                "Abra a LISTA de Pagamentos na janela do Chrome (ou recarregue-a "
                "com F5) e tente de novo.")

        catalogos = Catalogos(pagina, self._cabecalhos, self._log)
        self._log("Lendo os cadastros do Mais Controle:")
        catalogos.carregar()
        return catalogos

    def _carregar_obras(self, api):
        """As obras saem do REST, pela mesma porta da aba Contratos.

        O caminho antigo era GraphQL, e o host dele (`execute-api`) só entra
        nos cabeçalhos quando o ERP carrega o FORMULÁRIO de lançamento. Esta
        aba passa pela tela de PAGAMENTOS, que nunca chama o GraphQL — então
        `obras` vinha 0 e todo lançamento falhava com "Obra não encontrado.
        Nada parecido no cadastro — talvez precise ser criado lá", mandando
        procurar no ERP um cadastro que está lá, certo, o tempo todo.

        `garantir_credenciais_anexos` é quem sabe achar a credencial do outro
        back-end sem ter um lançamento na mão — ela procura a isca sozinha.
        """
        try:
            api.garantir_credenciais_anexos(self._log)
            self.catalogos.definir_obras(api.listar_obras(self._log))
        except Exception as e:                              # noqa: BLE001
            # Sem obras o lançamento não sai, mas o resto do cadastro serve
            # para conferir — e o motivo tem de aparecer, senão vira de novo
            # um "obras: 0" sem explicação.
            self.catalogos.definir_obras([])
            self._log(f"  aviso (obras): {e}")

    def recarregar_contas(self):
        """Gancho do "Atualizar contas" do menu: relê o cadastro local.

        Com um comando desta aba no navegador (conferir, lançar) não relê:
        `_recarregar_cadastros` zera os catálogos do ERP que ele está usando."""
        if self.anx.dona_ocupada(aba=self) is self:
            if not self._recarga_pendente:
                self._log("As contas novas entram nos Aportes quando o "
                          "comando atual terminar.")
            self._recarga_pendente = True     # o `_drain` refaz ao terminar
            return
        self._recarga_pendente = False
        self._recarregar_cadastros()

    def _recarregar_cadastros(self):
        """Relê contas.csv e os cadastros do ERP. Para quando algo foi criado
        no Mais Controle com o app já aberto."""
        self.entidades = cadastro.carregar_contas()
        self.subcontas = cadastro.carregar_subcontas()
        self.obra_padrao = cadastro.config_obra_padrao()
        self._recarregar_listas()
        self.catalogos = None
        self._log("Cadastros locais relidos; os do ERP serão relidos no "
                  "próximo comando.")

    def _novo_cadastro(self):
        """Abre a janela única de cadastro (investidor / conta / pessoa).

        Lê, na thread do navegador: os aportadores e as obras do Mais
        Controle (a opção de investidor só escolhe nomes que o ERP conhece)
        e, da nuvem, conta, entidade e rateios FRESCOS — o motivo de clicar
        aqui costuma ser a conta que entrou hoje, e o cache só é regravado
        na abertura. Sem o ERP a janela abre do mesmo jeito, com a opção de
        investidor desligada."""
        if self.anx.avisar_se_ocupado("os Aportes", aba=self):
            return
        self.b_novo.configure(state="disabled")
        self.anx.submeter("Aportes — novo cadastro", self._t_novo_cadastro,
                          dona=self)

    def _cadastros(self):
        """Abre a janela Cadastros (ver e corrigir). Lê o mesmo que o Novo
        cadastro — as listas do ERP servem para escolher o contato certo —,
        mais o id de cada linha, que é por onde se corrige."""
        if self.anx.avisar_se_ocupado("os Aportes", aba=self):
            return
        self.b_cad.configure(state="disabled")
        self.anx.submeter("Aportes — cadastros",
                          lambda: self._t_novo_cadastro(janela="cadastros"),
                          dona=self)

    def _t_novo_cadastro(self, janela: str = "novo"):
        participantes = centros = None
        try:
            # `_preparar_sessao` não navega quando os catálogos já foram
            # lidos nesta sessão (Conferir, Lançar ou um cadastro anterior).
            self._preparar_sessao()
            participantes = sorted(
                {p.get("name", "").strip()
                 for p in self.catalogos.participantes.values()} - {""},
                key=util.norm_espaco)
            centros = sorted(
                {o.get("name", "").strip()
                 for o in getattr(self.catalogos, "obras", {}).values()} - {""},
                key=util.norm_espaco) or None
        except Exception as e:                              # noqa: BLE001
            self._log(f"  aviso: aportadores e obras do Mais Controle não "
                      f"vieram ({e}); a opção de investidor fica desligada.")
            participantes = centros = None
        try:
            from nuvem import sessao
            token = sessao.token()
            contas, entidades = novo_cadastro.ler(token)
            if janela == "cadastros":
                entidades = cadastros.ler(token)       # com o id
            rateios = rateio_subconta.ler_rateios(token)
        except Exception as e:                              # noqa: BLE001
            self._log(f"[!] Não deu para ler o cadastro da nuvem: {e}")
            self.after(0, lambda: (self.b_novo.configure(state="normal"),
                                   self.b_cad.configure(state="normal")))
            return
        abrir = (self._abrir_cadastros if janela == "cadastros"
                 else self._perguntar_novo)
        self.after(0, lambda: abrir(
            token, contas, entidades, rateios, participantes, centros))

    def _no_fundo(self, tarefa, depois, falhou: str, ao_fim=None,
                  titulo: str = "Novo cadastro"):
        """Roda `tarefa` numa thread e entrega o resultado a `depois` na
        thread do Tk. Erro vira janela com `falhou`."""
        resposta: queue.Queue = queue.Queue()

        def rodar():
            try:
                resposta.put(("ok", tarefa()))
            except Exception as e:                          # noqa: BLE001
                resposta.put(("erro", e))

        def esperar():
            try:
                tipo, valor = resposta.get_nowait()
            except queue.Empty:
                self.after(100, esperar)
                return
            if ao_fim:
                ao_fim()
            if tipo == "erro":
                self._log(f"[!] {falhou} {valor}")
                messagebox.showerror(titulo,
                                     widgets.recado_de_erro(valor, falhou))
                return
            depois(valor)

        threading.Thread(target=rodar, daemon=True).start()
        self.after(100, esperar)

    def _abrir_cadastros(self, token, contas, entidades, rateios,
                         participantes, centros):
        from .cadastros_dialogo import abrir
        self.b_cad.configure(state="normal")
        atual = {"entidades": entidades}

        def gravar(antes, mud, pronto):
            def feito(gravado):
                atual["entidades"] = gravado.entidades
                self._cadastro_corrigido(antes, mud, gravado)
                pronto(gravado.entidades)

            def ao_fim():
                self.b_lancar.configure(state="normal")
                self.acao_enter.configure(state="normal")

            # Enquanto o banco não responde, nada entra na lista nem vai
            # para o ERP: a correção chegaria no meio e o resto sairia com
            # a conta nova.
            self.b_lancar.configure(state="disabled")
            self.acao_enter.configure(state="disabled")
            self._no_fundo(lambda: cadastros.gravar(token, antes["id"], mud,
                                                    atual["entidades"]),
                           feito, "Não deu para corrigir o cadastro.",
                           ao_fim=ao_fim, titulo="Cadastros")

        r = abrir(self.winfo_toplevel(), entidades=entidades, rateios=rateios,
                  contas=contas, participantes=participantes, gravar=gravar,
                  em_uso=self._motivo_para_nao_corrigir)
        if r and r[0] == "rateio":
            self._perguntar_novo(token, contas, atual["entidades"], rateios,
                                 participantes, centros, conta_inicial=r[1])

    def _motivo_para_nao_corrigir(self, entidade) -> str:
        """"" quando dá para corrigir agora; senão, a frase da recusa.

        Aporte lançado pela METADE trava QUALQUER correção, e não só a da
        linha dele: a correção relê a lista inteira do banco, e o que outra
        máquina mudou nesse meio-tempo entraria junto — o resto do aporte
        sairia com a conta nova. A memória do que já entrou (`criados`, e o
        de resultado incerto, `incertos`) é por posição, e só vale com o
        cadastro de quando começou."""
        if any(self.criados) or any(self.incertos):
            return ("Há um aporte na lista \"A lançar\" que já entrou em "
                    "parte no Mais Controle. Termine esse lançamento (ou "
                    "tire-o da lista) antes de corrigir cadastros.")
        if cadastros.em_uso(entidade, [(op.pagador, op.recebedor)
                                       for op in self.operacoes]):
            return (f"\"{entidade['nome_exibicao']}\" está na lista \"A "
                    "lançar\". Lance ou tire da lista antes de corrigir — "
                    "corrigir no meio pode lançar o aporte em dobro ou no "
                    "lugar errado.")
        return ""

    def _cadastro_corrigido(self, antes, mud, gravado):
        pagou, recebeu = self.cb_pagador.get(), self.cb_recebedor.get()
        # Do que o banco devolveu, e não do contas.csv: se a regravação
        # falhou (arquivo aberto no Excel), reler traria o cadastro antigo
        # com o log dizendo "corrigido".
        self.entidades = (cadastros.como_dict(gravado.entidades)
                          or cadastro.carregar_contas())
        self._recarregar_listas()
        novo_nome = mud.get("nome_exibicao")
        voltou = True
        for combo, escolhido in ((self.cb_pagador, pagou),
                                 (self.cb_recebedor, recebeu)):
            if novo_nome and escolhido == antes["nome_exibicao"]:
                escolhido = novo_nome
            if escolhido in combo.valores_completos():
                combo.set(escolhido)
            else:
                voltou = False
        # O mesmo cadastro com outro nome não é par novo para o "Lançar".
        self._acompanhar_par((pagou.strip(), recebeu.strip()), voltou)
        self._log(f"Cadastro corrigido: {antes['nome_exibicao']} — "
                  + "; ".join(f"{c}: \"{antes.get(c) or ''}\" → "
                              f"\"{v or ''}\"" for c, v in mud.items())
                  + ". Clique em Conferir cadastro para ver se os nomes "
                    "batem com o Mais Controle.")
        for aviso in gravado.avisos:
            self._log(f"  aviso: {aviso}")
        # A lista do banco pode ter trazido mudança de OUTRA máquina:
        # operação cujo nome sumiu não pode seguir para o Lançar calada.
        for op in self.operacoes:
            for nome in (op.pagador, op.recebedor):
                if (nome not in self.entidades and
                        not nome.startswith(cadastro.INVESTIDOR_PREFIXO)):
                    self._log(f"[!] \"{nome}\", da lista A lançar, não está "
                              "mais no cadastro. Tire essa operação e "
                              "adicione de novo com o nome atual.")
        widgets.registrar_atividade(
            "apt", "Cadastro corrigido", "ok", antes["nome_exibicao"],
            {"campos": len(mud)})

    def _perguntar_novo(self, token, contas, entidades, rateios,
                        participantes, centros, conta_inicial=None):
        from .novo_cadastro_dialogo import perguntar
        self.b_novo.configure(state="normal")
        r = perguntar(self.winfo_toplevel(), contas, entidades, rateios,
                      participantes, centros, conta_inicial=conta_inicial)
        if r is None:
            return
        tipo, dados = r
        if tipo == "investidor":
            self._gravar_investidor(token, dados, entidades)
            return
        self.b_novo.configure(state="disabled")
        self._no_fundo(lambda: novo_cadastro.gravar(token, dados),
                       lambda _r: self._cadastrou(dados),
                       "Não deu para cadastrar. Se o recado for de nome "
                       "repetido, ele já entrou: clique em Recarregar "
                       "cadastros.",
                       ao_fim=lambda: self.b_novo.configure(state="normal"))

    def _gravar_investidor(self, token, inv, entidades):
        if self._subconta_em_andamento(inv.numero):
            messagebox.showwarning(
                "Novo cadastro",
                f"A lista \"A lançar\" tem um aporte da subconta {inv.numero} "
                "que já entrou (ou pode ter entrado) em parte no Mais Controle.\n\nTermine esse "
                "lançamento (ou tire-o da lista) antes de mudar o rateio — "
                "senão o que falta seria redividido e lançaria valor a mais.")
            return

        def gravou(criou):
            pagou, recebeu = self.cb_pagador.get(), self.cb_recebedor.get()
            self.entidades = cadastro.carregar_contas()
            self.subcontas = cadastro.carregar_subcontas()
            self._recarregar_listas()
            self._restaurar_escolha(pagou, recebeu)
            self._atualizar_total()
            pcts = regras.percentuais_dos_pesos(inv.aportadores, inv.pesos)
            self._log(
                f"Subconta de investidor {inv.numero} gravada"
                + (" (conta nova em Recebeu)" if criou else "") + ": "
                + ", ".join(f"{a} {str(p).replace('.', ',')}%"
                            for a, p in zip(inv.aportadores, pcts))
                + f"; {len(inv.obras)} obra(s), partes iguais. Para lançar: "
                f"Pagou \"{inv.em_pagou}\", tipo '{regras.TIPO_INVESTIDOR}', "
                "modo 'Só recebimento'.")
            widgets.registrar_atividade(
                "apt", "Subconta de investidor", "ok", inv.numero,
                {"aportadores": len(inv.aportadores), "obras": len(inv.obras)})

        def ao_fim():
            # Deu certo ou não, o cache já tem o que o banco tem.
            self.entidades = cadastro.carregar_contas()
            self.subcontas = cadastro.carregar_subcontas()
            self.b_novo.configure(state="normal")

        self.b_novo.configure(state="disabled")
        self._no_fundo(
            lambda: novo_cadastro.gravar_investidor(token, inv, entidades),
            gravou, "Não deu para gravar a subconta de investidor.",
            ao_fim=ao_fim, titulo="Novo cadastro")

    def _restaurar_escolha(self, pagou: str, recebeu: str) -> None:
        """Devolve Pagou/Recebeu ao que estava antes de recarregar as listas.

        A subconta volta pelo NÚMERO, não pelo texto: o rótulo dela leva os
        investidores (`regras.rotulo_investidor`), e gravar o rateio muda
        esse rótulo. Comparando o texto, a escolha caía no 1º nome da lista
        com tipo e Recebeu ainda de investidor."""
        numero = numero_subconta(pagou.strip(), self.subcontas)
        voltou = True
        if numero is not None:
            self.cb_pagador.set(
                regras.rotulo_investidor(numero, self.subcontas[numero]))
        elif pagou in self.cb_pagador.valores_completos():
            self.cb_pagador.set(pagou)
        else:
            voltou = False
        if recebeu in self.cb_recebedor.valores_completos():
            self.cb_recebedor.set(recebeu)
        else:
            voltou = False
        # A mesma subconta com rótulo novo não é par novo para o "Lançar".
        AportesFrame._acompanhar_par(self, (pagou.strip(), recebeu.strip()), voltou)
        # O que não voltou ficou no 1º nome: tipo e modo acompanham.
        self._pagador_escolhido()

    def _cadastrou(self, novo):
        # A escolha de Pagou/Recebeu sobrevive: `_recarregar_listas` põe o
        # 1º e o 2º nomes, e quem já tinha escolhido as contas e só parou
        # para cadastrar um nome adicionaria a operação entre as erradas.
        pagou, recebeu = self.cb_pagador.get(), self.cb_recebedor.get()
        # Só a lista: `_recarregar_cadastros` zeraria os catálogos do ERP à
        # toa, e a lista "A lançar" continua intacta.
        self.entidades = cadastro.carregar_contas()
        self._recarregar_listas()
        self._restaurar_escolha(pagou, recebeu)
        self._log(f"Cadastrado: {novo.nome_exibicao.strip()} — contato "
                  f"\"{novo.nome_oficial.strip()}\""
                  + (f", conta \"{novo.conta.strip()}\"" if novo.conta.strip()
                     else " (sem conta)")
                  + ". Já está em Pagou/Recebeu. Clique em Conferir cadastro "
                    "para ver se os nomes batem com o Mais Controle.")
        widgets.registrar_atividade(
            "apt", "Novo cadastro", "ok", novo.nome_exibicao.strip(),
            {"conta": novo.conta.strip() or None})

    def _subconta_em_andamento(self, numero: str) -> bool:
        """Há na lista um aporte desta subconta lançado pela METADE?

        `criados` guarda a POSIÇÃO de cada item do rateio, não o par (CC ×
        investidor). Trocar o rateio no meio muda o que cada posição quer
        dizer: o próximo Lançar pularia um par nunca criado e criaria outros
        com o valor redividido — dinheiro a mais no ERP."""
        for op, feitos, incertos in zip(self.operacoes, self.criados,
                                        self.incertos):
            # Incerto também: a posição dele fica pulada, e com o rateio novo
            # ela passaria a querer dizer outro par.
            if ((feitos or incertos)
                    and numero_subconta(op.pagador, {numero: {}}) == numero):
                return True
        return False

    def _marcar(self, i_op: int, i_item: int, item: dict, onde: set[int]):
        """Marca a posição como criada ou incerta (`onde`) e guarda a
        assinatura do lançamento junto — sempre os dois, ou a marca não se
        confere depois."""
        self.assinaturas[i_op][i_item] = assinatura(item)
        onde.add(i_item)

    def _marcas_conferem(self, i_op: int, itens: list[dict]) -> bool:
        """Cada posição marcada da operação ainda é o MESMO lançamento?

        Não bate quando o rateio mudou desde a marca — par (CC × investidor)
        em outra posição, peso novo, obra a mais ou a menos. Marca sem
        assinatura também não bate: sem ela não há como conferir, e na dúvida
        o lado seguro é não lançar."""
        marcadas = self.criados[i_op] | self.incertos[i_op]
        guardadas = self.assinaturas[i_op]
        return all(i < len(itens) and i in guardadas
                   and guardadas[i] == assinatura(itens[i])
                   for i in marcadas)

    def _recado_rateio_mudou(self, op) -> str:
        return (f"{op.resumo()}\n\nO rateio desta operação mudou depois que "
                "parte dela já tinha entrado (ou pode ter entrado) no Mais "
                "Controle — o \"Atualizar contas\" ou um cadastro novo. Lançar "
                "pelo rateio novo pularia um lançamento que nunca entrou e "
                "criaria outro em dobro.\n\nConfira no Mais Controle o que "
                "entrou, lance o resto à mão e tire a operação da lista.")

    def _conferir(self):
        if self.anx.avisar_se_ocupado("os Aportes", aba=self):
            return
        self.anx.submeter("Aportes — conferir cadastro", self._t_conferir,
                          dona=self)

    def _t_conferir(self):
        try:
            self._preparar_sessao()
            resultado = self.catalogos.conferir(self.entidades)
        except Exception as e:                              # noqa: BLE001
            # Roda numa thread: o que não for capturado aqui vira uma exceção
            # guardada no Future e some — a aba fica parada, sem mensagem, e
            # parece que o botão não fez nada.
            self._log(f"[!] {e}")
            if not isinstance(e, (RuntimeError, ErroLancamento)):
                import traceback
                self._log(traceback.format_exc())
            return
        self._log(f"\n{len(resultado['ok'])} de {len(self.entidades)} contas "
                  "existem no Mais Controle.")
        for item in resultado["faltando"]:
            self._log(f"  NAO ENCONTRADA: {item['nome']}")
            for p in item["problemas"]:
                self._log(f"     {p['o_que']}: \"{p['procurado']}\"")
                for parecido in p["parecidos"]:
                    self._log(f"        parecido no ERP: \"{parecido}\"")
        if not resultado["faltando"]:
            self._log("Nenhuma pendência de cadastro.")

    def _resolver_incertos(self):
        """Antes de lançar: para cada lançamento de resultado incerto, pergunta
        se ele entrou. Sim vai para `criados` (não se relança), Não volta a
        ser lançado, Cancelar deixa como está (continua pulado).

        Sem esta pergunta a única saída era tirar a operação da lista e
        digitá-la de novo — e uma operação com rateio volta INTEIRA, criando
        outra vez os lançamentos que já tinham entrado."""
        for i_op, op in enumerate(self.operacoes):
            if not self.incertos[i_op]:
                continue
            itens = expandir(op, self.entidades, self.subcontas,
                             self.obra_padrao)
            if not self._marcas_conferem(i_op, itens):
                # O rateio mudou desde a tentativa: a posição não diz mais
                # qual lançamento era. Perguntar por ela seria pedir que se
                # conferisse no ERP outro par — e "não entrou" relançaria.
                messagebox.showwarning("Lançamento incerto",
                                       self._recado_rateio_mudou(op))
                continue
            for i_item in sorted(self.incertos[i_op]):
                item = itens[i_item]
                resposta = messagebox.askyesnocancel(
                    "Lançamento incerto",
                    "Na última tentativa o navegador caiu durante este "
                    f"lançamento:\n\n{op.resumo()}\n"
                    f"{item.get('descricao', '')} · "
                    f"{widgets.brl(item.get('valor', 0))}\n\n"
                    "Confira no Mais Controle. Ele ENTROU?\n\n"
                    "Sim — entrou (não será lançado de novo)\n"
                    "Não — não entrou (será lançado agora)\n"
                    "Cancelar — ainda não conferi (fica pulado)",
                    default="cancel", icon="warning")
                if resposta is True:
                    # A assinatura guardada já é a deste item: foi conferida.
                    self.criados[i_op].add(i_item)
                    self.incertos[i_op].discard(i_item)
                elif resposta is False:
                    self.incertos[i_op].discard(i_item)
                    self.assinaturas[i_op].pop(i_item, None)

    def _lancar(self):
        if not self.operacoes:
            messagebox.showinfo("Aportes", "A lista está vazia.")
            return
        if self._lista_travada():
            return
        self._resolver_incertos()
        # Só o que o `_t_lancar` vai de fato criar — sem os já criados, os
        # incertos e as operações recusadas (rateio mudou): é este número que
        # se compara depois com o Mais Controle.
        n, total = 0, 0
        for i_op, o in enumerate(self.operacoes):
            itens = expandir(o, self.entidades, self.subcontas, self.obra_padrao)
            if not self._marcas_conferem(i_op, itens):
                continue
            fora = self.criados[i_op] | self.incertos[i_op]
            somas = {}
            for i_item, item in enumerate(itens):
                if i_item not in fora:
                    n += 1
                    tipo = item["tipo_lancamento"]
                    somas[tipo] = somas.get(tipo, 0) + item["valor"]
            # Pagamento e recebimento são as duas pontas do MESMO dinheiro:
            # somar os dois mostraria o dobro do aporte.
            total += max(somas.values(), default=0)
        # Confirmação explícita: daqui em diante escreve no sistema, e desfazer
        # significa apagar lançamento por lançamento na tela do ERP.
        if not messagebox.askyesno(
                "Confirmar",
                f"Criar {n} lançamento(s) no Mais Controle, "
                f"somando {widgets.brl(total)}?\n\nIsso escreve no sistema.",
                default="no"):
            return
        if self.anx.avisar_se_ocupado("os Aportes", aba=self):
            return
        self.b_lancar.configure(state="disabled")
        self.anx.submeter("Aportes — lançar", self._t_lancar, dona=self)

    def _rateios_frescos(self):
        """Antes de montar o plano: o rateio das subcontas da lista como o
        BANCO tem agora. Outra máquina pode tê-lo mudado depois que esta
        abriu, e lançar pelo cache velho rateia pelos CCs de antes.

        Sem rede, segue com o cache (como sempre foi) e diz. Mudou num
        aporte já lançado em parte: PARA — redividir o que falta lançaria
        valor a mais (ver `_subconta_em_andamento`)."""
        numeros = {numero_subconta(op.pagador, self.subcontas)
                   for op in self.operacoes} - {None}
        if not numeros:
            return
        try:
            from nuvem import sessao
            frescos = rateio_subconta.ler_rateios(sessao.token())
        except Exception as e:                              # noqa: BLE001
            self._log(f"  aviso: não deu para conferir o rateio na nuvem "
                      f"({e}); seguindo com o desta máquina.")
            return
        for numero in sorted(numeros):
            if not rateio_subconta.mudou(self.subcontas, frescos, numero):
                continue
            if self._subconta_em_andamento(numero):
                raise RuntimeError(
                    f"o rateio da subconta {numero} mudou na nuvem depois que "
                    "parte deste aporte já tinha sido lançada. Confira no Mais "
                    "Controle o que entrou e tire a operação da lista antes de "
                    "lançar o resto.")
            self._log(f"  O rateio da subconta {numero} mudou na nuvem; "
                      "lançando pelo atual.")
            self.subcontas[numero] = frescos[numero]

    def _t_lancar(self):
        try:
            self._preparar_sessao()
            self._rateios_frescos()
            id_usuario = self.catalogos.cabecalho("user-id")
            if not id_usuario:
                raise RuntimeError("não achei o usuário responsável.")

            # Só o que AINDA não entrou no ERP. Numa segunda tentativa depois
            # de falha parcial, repetir o que deu certo duplicaria o aporte.
            plano = []                      # (i_op, i_item, item)
            pulados = incertos = recusadas = 0
            for i_op, op in enumerate(self.operacoes):
                itens = expandir(op, self.entidades, self.subcontas,
                                 self.obra_padrao)
                if not self._marcas_conferem(i_op, itens):
                    # Rateio trocado desde a marca: pular por posição pularia
                    # outro par e criaria o marcado em dobro. A operação
                    # INTEIRA fica de fora até alguém conferir no ERP.
                    recusadas += 1
                    self._log("\nNÃO LANÇADA — " + self._recado_rateio_mudou(op))
                    continue
                for i_item, item in enumerate(itens):
                    if i_item in self.criados[i_op]:
                        pulados += 1
                        continue
                    if i_item in self.incertos[i_op]:
                        incertos += 1
                        continue
                    plano.append((i_op, i_item, item))

            if pulados:
                self._log(f"\n{pulados} lançamento(s) já criado(s) numa tentativa "
                          "anterior — pulados para não duplicar.")
            if incertos:
                self._log(f"\n{incertos} lançamento(s) de resultado incerto (o "
                          "navegador caiu no meio) — NÃO relançados. Confira no "
                          "Mais Controle e clique em Lançar de novo: o app "
                          "pergunta, um por um, se entrou.")
            if not plano:
                if not recusadas:
                    self._log("Nada a criar: tudo desta lista já foi lançado.")
                self.after(0, self._retirar_concluidas)
                return

            self._log(f"\nCriando {len(plano)} lançamento(s):")
            feitos, falhas = 0, []
            for i, (i_op, i_item, item) in enumerate(plano, 1):
                # Antes do `pop`: o tipo faz parte da assinatura.
                assinado = dict(item)
                especie = item.pop("tipo_lancamento")
                try:
                    if especie == "pagamento":
                        r = criar_pagamento(self.catalogos, id_usuario=id_usuario,
                                            **item)
                    else:
                        r = criar_recebimento(self.catalogos,
                                              id_usuario=id_usuario, **item)
                except ErroLancamento as e:
                    self._log(f"  {i}/{len(plano)} FALHOU: {e}")
                    falhas.append(str(e))
                    continue
                except Exception as e:                      # noqa: BLE001
                    # Não é recusa do ERP: o navegador caiu com o POST talvez
                    # já entregue. Não dá para saber se entrou, então não se
                    # relança — e o resto do plano para aqui, porque o
                    # navegador que caiu derrubaria os próximos do mesmo jeito.
                    self._marcar(i_op, i_item, assinado, self.incertos[i_op])
                    self._log(f"  {i}/{len(plano)} INCERTO — {especie} "
                              f"{widgets.brl(item['valor'])}: {e}\n"
                              "  Confira no Mais Controle se entrou e clique em "
                              "Lançar de novo: o app pergunta antes de relançar. "
                              "O resto da lista parou aqui.")
                    falhas.append(f"resultado incerto: {e}")
                    break
                # O que decide "não crie de novo" é EXISTIR NO ERP, não ter
                # dado tudo certo. `criar_recebimento` tem saídas em que a
                # venda JÁ FOI criada e o resultado é `ok=False` — baixa que
                # falhou, parcela que não apareceu na resposta. Marcando só
                # pelo `ok`, o clique seguinte em "Lançar" criava uma SEGUNDA
                # venda do mesmo valor, e desfazer isso é à mão, lançamento
                # por lançamento. Marca antes de qualquer outra coisa: se o
                # app morrer aqui, o pior caso é a lista sobreviver sabendo o
                # que já foi.
                if r.ok or r.id_criado:
                    self._marcar(i_op, i_item, assinado, self.criados[i_op])
                if r.ok:
                    feitos += 1
                    self._log(f"  {i}/{len(plano)} ok — {especie} "
                              f"{widgets.brl(item['valor'])}")
                elif r.id_criado:
                    # Existe no ERP e não está redondo. É diferente de falhar:
                    # relançar duplica, e ignorar deixa dinheiro em aberto.
                    self._log(f"  {i}/{len(plano)} ATENÇÃO — criado no ERP, mas "
                              f"pendente: {r.erro}")
                    falhas.append(r.erro or "criado, pendente de conferência")
                else:
                    self._log(f"  {i}/{len(plano)} FALHOU: {r.erro}")
                    falhas.append(r.erro or "erro desconhecido")

            self._log(f"\n{feitos} criado(s), {len(falhas)} com problema.")
            widgets.registrar_atividade(
                "apt", "Lançar aportes", "atencao" if falhas else "ok",
                f"{feitos} criado(s)"
                + (f" · {len(falhas)} com problema" if falhas else ""),
                {"criados": feitos, "falhas": len(falhas)})
            self.after(0, self._retirar_concluidas)
        except Exception as e:                              # noqa: BLE001
            # Ver o comentário em _t_conferir: exceção não capturada numa
            # thread some dentro do Future e a aba fica muda. Aqui é pior —
            # o usuário não saberia se algum lançamento chegou a ser criado.
            self._log(f"[!] {e}")
            if not isinstance(e, RuntimeError):
                import traceback
                self._log(traceback.format_exc())
            self._log("Confira no Mais Controle o que entrou antes do erro; a "
                      "lista guarda o que já foi criado e não repete.")
            self.after(0, self._retirar_concluidas)
        finally:
            self.after(0, lambda: self.b_lancar.configure(state="normal"))
