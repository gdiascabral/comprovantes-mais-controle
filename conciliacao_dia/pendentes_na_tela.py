# -*- coding: utf-8 -*-
"""O cartão "Conciliar pendentes" da aba Conciliação (23/12/2026).

Depois de importar o OFX, lê as pendentes do Mais Controle, mostra que título
cada linha paga e concilia só o que ficou marcado, depois do sim. A regra é a
`pendentes_regras`; quem fala com o ERP é a `pendentes_erp`. Aqui só se
desenha: o trabalho roda na vaga do Anexar e volta pela fila."""
from __future__ import annotations

import queue
import threading
from tkinter import messagebox, ttk

import util
import widgets

from . import pendentes_erp as erp
from . import pendentes_regras as regras

TITULO = "Conciliação"
OCUPADO = "Conciliação — pendentes"
MARCADA, DESMARCADA = "☑", "☐"
SEM_LEITURA = ("Depois de importar o OFX, lê as pendentes das contas marcadas acima (ou, sem "
               "marca, das que receberam OFX no último dia) e mostra que título cada uma paga. "
               "Nada é conciliado antes de você confirmar.")
px = widgets.px


def _dia(iso: str) -> str:
    return "/".join(reversed(iso.split("-")))


def _reais(centavos: int) -> str:
    return widgets.brl(abs(centavos) / 100)


class PendentesNaTela:
    COLS = (("data", "DATA", 90, "w"), ("valor", "VALOR", 100, "e"),
            ("banco", "NO BANCO", 230, "w"), ("titulo", "TÍTULO / MOTIVO", 330, "w"))

    def __init__(self, pai, tela):
        self.tela = tela
        self.q = queue.Queue()
        self.worker = None
        self._trabalhando = False
        self._fechado = False
        self._parar = threading.Event()
        self._pode = False
        self.contas: list = []              # [(conta, pares, sobras, erro)]
        self.marcados: set[str] = set()
        self.feitos: dict[str, tuple] = {}  # parcela -> (estado, texto)
        self.lbl = ttk.Label(pai, style="Tenue.TLabel", text=SEM_LEITURA, justify="left")
        self.lbl.pack(fill="x", anchor="w")
        self.lbl.bind("<Configure>", self._quebrar, add="+")
        self.t = tela._tabela(pai, self.COLS, "FORNECEDOR", altura=12)
        self.t.bind("<Button-1>", self._clique, add="+")
        self.t.bind("<space>", self._espaco, add="+")
        barra = ttk.Frame(pai)
        barra.pack(fill="x", pady=px((8, 0)))
        self.b_ler = widgets.Botao(barra, "Ler as pendentes", papel="neutro", state="disabled",
                                   command=self.ler)
        self.b_ler.pack(side="left")
        self.b_parar = widgets.Botao(barra, "Parar", papel="neutro", state="disabled",
                                     command=self.parar)
        self.b_parar.pack(side="right")
        self.b_conciliar = widgets.Botao(barra, "Conciliar as marcadas", papel="acao",
                                         state="disabled", command=self.conciliar)
        self.b_conciliar.pack(side="right", padx=px((0, 8)))
        self.lbl.after(200, self._drain)

    def _quebrar(self, e):
        if e.width > 1 and str(self.lbl.cget("wraplength")) != str(e.width):
            self.lbl.configure(wraplength=e.width)

    # ------------------------------------------------------------ estado
    def ocupado(self) -> str | None:
        return OCUPADO if self._trabalhando else None

    def ligar(self, pode: bool) -> None:
        self._pode = bool(pode)
        self._botoes()

    def _botoes(self):
        livre = not self._trabalhando
        self.b_ler.configure(state="normal" if self._pode and livre else "disabled")
        self.b_conciliar.configure(state="normal" if self.marcados and livre else "disabled")
        self.b_parar.configure(state="disabled" if livre else "normal")

    def parar(self):
        self._parar.set()
        self.tela.q.put(("status", "Parando antes da próxima linha..."))

    def fechar(self):
        self._fechado = True
        self._parar.set()

    def _pares(self):
        return {x.parcela: (conta, x) for conta, pares, _, _ in self.contas for x in pares}

    # ------------------------------------------------------------ ler
    def ler(self):
        tela = self.tela
        if self._trabalhando:
            return
        if self.tela.anx.avisar_se_ocupado("a Conciliação", aba=self.tela):
            return
        ids = set(tela.marcadas) or erp.contas_com_ofx(tela._pasta_ofx())
        contas = [c for c in tela.contas_ofx if c.erp_id in ids]
        if not contas:
            messagebox.showinfo(TITULO, "Nenhum OFX importado por este computador nos últimos "
                                        "dias. Marque na lista de cima as contas a conciliar.")
            return
        self._comecar(f"Lendo as pendentes de {len(contas)} conta(s)...", "ler as pendentes",
                      self._t_ler, contas)

    def _comecar(self, frase, nome, tarefa, *args):
        self._parar.clear()
        self._trabalhando = True
        self._botoes()
        self.tela.q.put(("status", frase))
        self.tela.q.put(("ocupado", True))
        try:
            self.worker = self.tela.anx.submeter(f"Conciliação — {nome}", tarefa, *args,
                                                 dona=self.tela)
        except Exception as e:                              # noqa: BLE001
            self.tela._log("\n" + widgets.recado_de_erro(e, "Não consegui começar."))
            self.q.put(("fim", "Não consegui começar — veja o Registro."))

    def _acesso(self):
        api = self.tela.anx.garantir_sessao(self.tela._log)
        return api, erp.do_anexar(api, self.tela._log)

    def _t_ler(self, contas):
        fim = "A leitura das pendentes parou — veja o Registro."
        try:
            incertos = erp.incertos(self.tela._pasta_ofx())
            html = regras.descricoes_do_html(erp.textos_html(self.tela._pasta_pagamentos()))
            api, ac = self._acesso()
            saida = []
            for i, c in enumerate(contas):
                if self._parar.is_set():
                    saida.append((c, [], [], "não foi lida (Parar)"))
                    continue
                self.tela.q.put(("status", f"Lendo as pendentes: {c.nome} ({i + 1} de "
                                           f"{len(contas)})"))
                try:
                    if self._nome_repetido(c):
                        raise erp.ErpNaoRespondeu("há duas contas com o mesmo nome no ERP")
                    itens, titulos = erp.ler_conta(ac, c.erp_id, self._parar.is_set,
                                                    api.page.wait_for_timeout)
                    linhas = regras.linhas_do_ofx(erp.textos_ofx(self.tela._pasta_ofx(), c.erp_id))
                    if self._parar.is_set():
                        saida.append((c, [], [], "não foi lida até o fim (Parar)"))
                        continue
                    pares, sobras = regras.montar(itens, titulos, linhas, html, c.nome, incertos,
                                                  conta_id=c.erp_id)
                    abertas = erp.ler_parcelas(ac, regras.a_reler(itens, linhas, html, c.nome))
                    if abertas:
                        sobras += regras.sumidas(abertas, html, max(
                            ln.dia for ln in linhas if ln.centavos < 0))
                    saida.append((c, pares, sobras, ""))
                except Exception as e:                      # noqa: BLE001
                    saida.append((c, [], [], str(e) or type(e).__name__))
                    self.tela._log(f"[!] {c.nome}: não li as pendentes: {e}")
            self.q.put(("lido", self._reter_iguais(saida)))
            fim = "Pendentes lidas. Confira a lista antes de conciliar."
        except Exception as e:                              # noqa: BLE001
            self.tela._log("\n" + widgets.recado_de_erro(e, "Não consegui ler as pendentes."))
        finally:
            self.q.put(("fim", fim))

    def _nome_repetido(self, conta):
        nome = util.norm_espaco(conta.nome)
        return len({c.erp_id for c in self.tela.contas_ofx
                    if util.norm_espaco(c.nome) == nome}) > 1

    def _reter_iguais(self, saida):
        """Sem o par cuja linha existe igual numa conta que não foi lida."""
        pasta, lidas = self.tela._pasta_ofx(), {c.erp_id for c, _, _, erro in saida if not erro}
        nomes = {c.erp_id: c.nome for c in self.tela.contas_ofx}
        fora = {nomes.get(i, "outra conta"): regras.linhas_do_ofx(erp.textos_ofx(pasta, i))
                for i in erp.contas_com_ofx(pasta, todas=True) - lidas}
        novas = []
        for c, pares, sobras, erro in saida:
            livres, presos = regras.segurar_iguais(pares, fora)
            novas.append((c, livres, sobras + presos, erro))
        return novas

    def _receber(self, contas):
        self.contas = contas
        self.feitos = {}
        self.marcados = {x.parcela for _, pares, _, _ in contas for x in pares if x.certo}
        self._desenhar()
        self._botoes()

    # ------------------------------------------------------------ lista
    def _desenhar(self):
        t = self.t
        t.delete(*t.get_children())
        for k, (conta, pares, sobras, erro) in enumerate(self.contas):
            n = len(pares) + len(sobras)
            resumo = f"não li: {erro}" if erro else (
                f"{len(pares)} de {n} com par" if n else "nada pendente")
            grupo = t.insert("", "end", iid=f"conta:{k}", text=f"{conta.nome} — {resumo}", open=True,
                             tags=("erro",) if erro else ())
            for x in pares:
                t.insert(grupo, "end", iid=x.parcela, values=(
                    _dia(x.dia), _reais(x.centavos), x.banco or x.memo,
                    " · ".join(p for p in (x.descricao or x.centro_de_custo, x.documento, x.prova)
                               if p)))
                self._linha(x)
            for j, s in enumerate(sobras):
                t.insert(grupo, "end", iid=f"sobra:{k}:{j}", text="    sem par", tags=("atencao",),
                         values=(_dia(s.dia), _reais(s.centavos), s.banco or s.memo, s.motivo))
        self._frase()

    def _linha(self, x):
        estado, texto = self.feitos.get(x.parcela, ("", ""))
        if estado:
            self.t.item(x.parcela, text=f"{widgets.MARCAS_ESTADO[estado]}  {x.favorecido}",
                        tags=(estado,))
            if texto:
                self.t.set(x.parcela, "titulo", texto)
            return
        marca = MARCADA if x.parcela in self.marcados else DESMARCADA
        self.t.item(x.parcela, text=f"{marca}  {x.favorecido}", tags=() if x.certo else ("atencao",))

    def _frase(self):
        pares = self._pares()
        sobras = sum(len(s) for _, _, s, _ in self.contas)
        total = sum(abs(pares[i][1].centavos) for i in self.marcados)
        self.lbl.configure(text=(
            f"{len(self.marcados)} de {len(pares)} marcadas para conciliar ({_reais(total)}) · "
            f"{sobras} sem par, com o motivo ao lado: essas ficam para a tela do Mais Controle. "
            "Em amarelo e desmarcada: confira antes de marcar, o motivo está ao lado."))

    def _alternar(self, parcela):
        if self._trabalhando or parcela in self.feitos or parcela not in self._pares():
            return
        self.marcados ^= {parcela}
        self._linha(self._pares()[parcela][1])
        self._frase()
        self._botoes()

    def _clique(self, ev):
        self._alternar(self.t.identify_row(ev.y))

    def _espaco(self, _ev):
        for iid in self.t.selection():
            self._alternar(iid)
        return "break"

    # ------------------------------------------------------------ conciliar
    def conciliar(self):
        if self._trabalhando or not self.marcados:
            return
        if self.tela.anx.avisar_se_ocupado("a Conciliação", aba=self.tela):
            return
        lotes = [(c, [x for x in pares if x.parcela in self.marcados])
                 for c, pares, _, _ in self.contas]
        lotes = [(c, pares) for c, pares in lotes if pares]
        n = sum(len(p) for _, p in lotes)
        total = sum(abs(x.centavos) for _, p in lotes for x in p)
        linhas = "\n".join(f"• {c.nome}: {len(p)} — {_reais(sum(abs(x.centavos) for x in p))}"
                           for c, p in lotes)
        if not messagebox.askokcancel(TITULO, (
                f"Conciliar {n} linha(s) no Mais Controle, {_reais(total)}?\n\n{linhas}\n\n"
                "Cada título recebe a baixa com a data do banco. O app confere um por um e para "
                "tudo no primeiro que sair diferente.")):
            return
        if self.tela.anx.avisar_se_ocupado("a Conciliação", aba=self.tela):
            return
        self._comecar(f"Conciliando {n} linha(s)...", "conciliar pendentes", self._t_conciliar, lotes)

    def _t_conciliar(self, lotes):
        feitos, fim = [], ""
        try:
            erp.incertos(self.tela._pasta_ofx())        # ilegível: nada é enviado
            api, ac = self._acesso()
            for conta, pares in lotes:
                if self._parar.is_set():
                    break

                def avisar(r, conta=conta):
                    self.q.put(("feito", r))
                    self.tela._log(f"{'✓' if r.situacao == erp.OK else '[!]'} {conta.nome}: "
                                   f"{_reais(r.par.centavos)} {r.par.favorecido}"
                                   + (f" — {r.motivo}" if r.motivo else " conciliado"))
                feitos += erp.conciliar(ac, conta.erp_id, pares, self.tela._pasta_ofx(),
                                        conta_nome=conta.nome, esperar=api.page.wait_for_timeout,
                                        parar=self._parar.is_set, avisar=avisar)
                if feitos and feitos[-1].situacao in (erp.INCERTO, erp.FALHOU):
                    fim = " Parei tudo no que saiu diferente: confira no ERP antes de seguir."
                    break
        except Exception as e:                              # noqa: BLE001
            self.tela._log("\n" + widgets.recado_de_erro(e, "A conciliação parou no meio."))
            fim = " Parou no meio: veja o Registro."
        finally:
            certos = sum(1 for r in feitos if r.situacao == erp.OK)
            outros = len(feitos) - certos
            self.q.put(("fim", f"{certos} de {sum(len(p) for _, p in lotes)} conciliada(s)."
                               + (f" {outros} com aviso: veja o Registro." if outros else "") + fim))

    def _feito(self, r):
        self.marcados.discard(r.par.parcela)
        estado = {erp.OK: "ok", erp.PULADO: "atencao"}.get(r.situacao, "erro")
        self.feitos[r.par.parcela] = (estado, r.motivo)
        self._linha(r.par)

    # ------------------------------------------------------------ fila
    def _drain_uma_vez(self):
        while True:
            try:
                tipo, valor = self.q.get_nowait()
            except queue.Empty:
                return
            if tipo == "lido":
                self._receber(valor)
            elif tipo == "feito":
                self._feito(valor)
            elif tipo == "fim":
                self._trabalhando = False
                self.tela.q.put(("ocupado", False))
                self.tela.q.put(("status", valor))
                if self.contas:
                    self._frase()
                self._botoes()

    def _drain(self):
        try:
            self._drain_uma_vez()
        except Exception as e:                              # noqa: BLE001
            self.tela._log(f"[!] falha ao atualizar a tela: {e!r}")
        finally:
            if not self._fechado:
                self.lbl.after(200, self._drain)
