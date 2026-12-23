# -*- coding: utf-8 -*-
"""
Comprovantes — Mais Controle (app unificado)

Janela em três faixas, no feitio de painel de controle:

  a barra azul do topo   logotipo, busca, estado do navegador, quem entrou;
  o menu branco (232 px) as dez telas, em quatro seções;
  o painel cinza         a tela aberta, feita de cartões brancos.

A primeira tela é o Início: quatro números do dia, a situação de cada rotina
e o que aconteceu por último. As outras nove continuam sendo as mesmas, com
o mesmo fluxo — o que mudou foi só a camada visual (ver `widgets.py`, que é
onde moram TODAS as cores e fontes do app).

Tema claro/escuro com opção "Automático" (segue o Windows), salvo em
"preferencias.json" ao lado do executável.
"""
import json
import sys
import threading
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

import util
import widgets

#: A medida de layout que segue a fonte. `px(14)` são "os 14 px de quem
#: desenhou esta tela a 100%", ditos na escala de hoje — a 150% saem 21, e
#: a 100% saem os mesmos 14. Ver o bloco do `px` no `widgets.py`.
px = widgets.px
from nuvem import (auditoria, cadastro, login_dialogo, rest, sessao,
                   usuarios)
from nuvem.usuarios_frame import UsuariosFrame
from inicio.inicio_frame import InicioFrame
from separar_renomear.separar_renomear import SepararFrame
from anexar.anexar_comprovantes import AnexarFrame
from anexar.anexar_novo import AnexarNovoFrame
from anexar.conferencia import ConferenciaFrame
from aportes.aportes_frame import AportesFrame
from relatorios.relatorio_frame import RelatorioFrame
from pagamentos_dia.pagamentos_frame import PagamentosDiaFrame
from extratos_sicoob.extratos_frame import ExtratosSicoobFrame
from conciliacao.frame import ConciliacaoFrame
from tela_do_dia.frame import TelaDoDiaFrame
from conciliacao_dia.frame import ConciliacaoDiaFrame
from tela_do_dia import sicoob_na_tela as _sicoob_na_tela
from tela_do_dia.controle_frame import ControleAportesFrame
from contratos.frame import ContratosFrame
from acessorias.frame import AcessoriasFrame
from baixar_comprovantes.comprovantes_frame import ComprovantesFrame


def _nitidez():
    """Deixa o texto nítido em telas de alta resolução (Windows)."""
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _versao_app():
    """Versão do código em uso (versao.txt gravado pela build)."""
    candidatos = [Path(__file__).resolve().parent]
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidatos.append(Path(base))
        candidatos.append(Path(base) / "codigo_embutido")
    for c in candidatos:
        try:
            return (c / "versao.txt").read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return None


def _versao_na_tela(versao: str | None) -> str:
    """"2.0.201" -> "v2.0.201": o número INTEIRO, com o "v" na frente.

    Até 14/09/2026 a tela mostrava só "v2.0" e o número de build ficava na
    dica do rótulo. O dono pediu o número inteiro de volta: é ele que diz, de
    relance, se a máquina já pegou a versão que acabou de ser liberada — e
    ninguém passa o cursor por cima de um rótulo para descobrir isso.

    Lixo entra e sai inteiro: versão que não tem a forma esperada é melhor
    aparecer estranha, que é a pista de que o `versao.txt` veio errado.
    """
    if not versao or not versao.strip():
        return ""
    limpa = versao.strip()
    partes = limpa.lstrip("vV").split(".")
    if len(partes) < 2 or not all(p.isdigit() for p in partes):
        return limpa
    return "v" + ".".join(partes)


def _pasta_dados() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def _token_ou_vazio(pasta) -> str:
    """O token da sessão, ou "" se não der para consegui-lo agora.

    Vazio faz a sincronização falhar com um recado, em vez de estourar: nesta
    altura o login já aconteceu, e o único jeito de chegar aqui sem token é a
    rede ter caído entre uma coisa e outra. Não é motivo para não abrir."""
    try:
        return sessao.token(pasta)
    except rest.ErroDaNuvem:
        return ""


def _sincronizar_painel(token: str, admin: bool) -> list[str]:
    """`nuvem.painel.sincronizar` com o resultado no diagnóstico. Devolve os
    avisos, que a tela mostra (revisão de dinheiro: conflito do painel só no
    log passaria semanas sem ninguém ver). Nunca levanta."""
    anotar = util.log("painel_nuvem").info
    try:
        from nuvem import painel
        r = painel.sincronizar(token, admin, util.pasta_base())
        for linha in r.linhas():
            anotar(linha)
        return list(r.avisos)
    except Exception as e:                                   # noqa: BLE001
        anotar(f"arquivos do painel: falha ao sincronizar ({e})")
        return [f"falha ao sincronizar ({e})"]


def _mostrar_avisos_do_painel(root, avisos: list[str]) -> None:
    if not avisos:
        return
    messagebox.showwarning(
        "Arquivos do painel",
        "Os arquivos do painel do Saldo (config, mapping e MODELO) não ficaram "
        "iguais aos da nuvem:\n\n" + "\n".join(f"• {a}" for a in avisos[:8])
        + "\n\nO app continua com os do disco. Se não souber resolver, avise o "
          "administrador.", parent=root)


def _carregar_prefs() -> dict:
    try:
        return json.loads((_pasta_dados() / "preferencias.json")
                          .read_text(encoding="utf-8"))
    except Exception:
        return {}


def _salvar_prefs(prefs: dict):
    try:
        (_pasta_dados() / "preferencias.json").write_text(
            json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _tema_do_sistema() -> str:
    """Lê a preferência de tema do Windows (claro/escuro)."""
    try:
        import winreg
        chave = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        claro, _ = winreg.QueryValueEx(chave, "AppsUseLightTheme")
        return "light" if claro else "dark"
    except Exception:
        return "light"


def main():
    _nitidez()
    # Liga o diagnóstico do `cnab240` ao `diagnostico.log`. O pacote é stdlib
    # pura (não importa `util`; `test_cnab240_pacote.py` cobra) e emite no
    # logger do próprio nome; esta linha pendura o handler no logger pai, e
    # tudo de lá sobe por propagação. NUNCA pendurar `NullHandler` no logger
    # `cnab240`: o `if not logger.handlers` do `util.log()` ficaria mudo.
    util.log("cnab240")
    _v = _versao_app()
    prefs = _carregar_prefs()
    escolha_tema = prefs.get("tema", "auto")

    root = tk.Tk()
    _v_tela = _versao_na_tela(_v)
    # O nome mudou em 29/10/2026 (pedido do dono): o app deixou de ser só de
    # comprovantes. O exe e o repositório seguem com o nome antigo.
    root.title("Automações — Mais Controle"
               + (f"  {_v_tela}" if _v_tela else ""))
    try:                                 # ícone da janela (se disponível)
        for _c in (Path(__file__).resolve().parent / "icone.ico",
                   Path(getattr(sys, "_MEIPASS", ".")) / "icone.ico"):
            if _c.exists():
                root.iconbitmap(str(_c))
                break
    except Exception:
        pass
    try:
        root.state("zoomed")            # janela ocupando a tela (Windows)
    except tk.TclError:
        root.geometry(f"{widgets.px(1150)}x{widgets.px(740)}")
    # A janela passa a ter um mínimo, e ele é PROPORCIONAL. Sem mínimo dava
    # para arrastar a borda até a moldura sumir; com um mínimo FIXO, quem
    # usa 150% teria o mesmo problema num número maior — ali o menu, a
    # barra e os cartões pedem 1,5× a largura, e 900 px já escondem a
    # coluna da direita do Início inteira.
    try:
        root.minsize(widgets.px(900), widgets.px(600))
    except tk.TclError:
        pass

    try:
        import sv_ttk                   # tema moderno (visual Windows 11)
    except Exception:
        sv_ttk = None

    def tema_efetivo(escolha: str) -> str:
        if escolha == "claro":
            return "light"
        if escolha == "escuro":
            return "dark"
        return _tema_do_sistema()       # automático

    if sv_ttk:
        sv_ttk.set_theme(tema_efetivo(escolha_tema))
    # Antes de construir qualquer aba: os estilos nomeados precisam existir na
    # hora em que os widgets pedem por eles, senão a primeira tela nasce com as
    # legendas na cor padrão e só acerta na primeira troca de tema.
    widgets.aplicar_estilos(tema_efetivo(escolha_tema) == "dark")
    # Antes da janela aparecer: a barra pintada depois do primeiro desenho
    # aparece clara por um instante e escurece na frente de quem olha.
    widgets.barra_de_titulo(root, tema_efetivo(escolha_tema) == "dark")

    # ---------------- quem está entrando
    # Antes de montar as abas: cada frame abre executor e estado próprios, e
    # construir tudo para depois recusar deixaria a janela piscando atrás do
    # diálogo. A principal fica escondida enquanto se pergunta; o tema já foi
    # aplicado acima, então o diálogo nasce na cor certa.
    #
    # Substituiu a senha de ativação, que era uma só para todo mundo e valia
    # para sempre naquela máquina.
    entrou, _recado = login_dialogo.entrar_sozinho(_pasta_dados())
    if not entrou:
        root.withdraw()
        if not login_dialogo.pedir_login(root, _pasta_dados()):
            root.destroy()
            return                       # sem entrar, o app não abre
        root.deiconify()
        try:
            root.state("zoomed")         # o withdraw desfaz a maximização
        except tk.TclError:
            pass

    # ---------------- a conta já foi liberada?
    # Entrar e PODER TRABALHAR são coisas diferentes desde a fase 3: qualquer
    # pessoa cria conta pela tela de login, e quem decide se ela trabalha aqui
    # é um administrador. Conta nova nasce `pendente`.
    #
    # A trava de verdade não é esta: é a RLS, que nega todo dado a quem não
    # tem perfil ativo. Isto aqui existe para a pessoa entender por que o app
    # está vazio, em vez de achar que ele quebrou.
    #
    # `conhecido` no teste, e não só `ativo`: situação vazia quer dizer "não
    # deu para perguntar ao servidor" — quem está sem internet com uma sessão
    # válida continua abrindo o app, como sempre abriu.
    _conta = sessao.quem(_pasta_dados())
    if _conta.conhecido and not _conta.ativo:
        root.withdraw()
        if not login_dialogo.avisar_que_espera(root, _pasta_dados()):
            root.destroy()
            return                       # ainda esperando: o app não abre
        root.deiconify()
        try:
            root.state("zoomed")
        except tk.TclError:
            pass

    # Relido DEPOIS da tela de espera: quem foi liberado ali mesmo, pelo botão
    # "Conferir de novo", chega aqui com o papel novo — e é o papel que decide
    # o menu daqui para baixo.
    _eu = sessao.quem(_pasta_dados())

    # A primeira linha da auditoria do dia. Não é zelo: sem ela, "quem estava
    # no app na hora em que isto foi gerado?" não tem resposta — e é a
    # pergunta que vem antes de todas as outras quando algo sai errado numa
    # remessa. Sobe numa thread solta e não pode atrasar a abertura.
    auditoria.registrar("Entrou no app",
                        _eu.papel or "papel ainda não conhecido")

    # ---------------- cadastro compartilhado
    # Aqui, e não dentro de cada aba: existe UM ponto onde a rede pode faltar,
    # ele acontece antes de qualquer trabalho começar, e o pior caso é rodar
    # com o cadastro de ontem. Espalhado pelas abas, viraria nove caminhos de
    # erro novos, cada um no meio de um lote.
    #
    # Falhar aqui NUNCA impede o app de abrir: os arquivos locais são a última
    # cópia, e é justamente quando o banco está fora do ar que eles importam.
    #
    # O `try` é o que torna a frase acima verdadeira. `sincronizar` engole a
    # falta de rede, mas deixa subir de propósito o que é assunto de quem cuida
    # do login (`rest.PrecisaEntrar`, do 401/403) — e aqui não há quem cuide:
    # esta linha roda ANTES de existir janela montada, e o exe é `--noconsole`,
    # então a exceção fechava o app sem tela, sem log e sem recado. Sessão
    # vencida entre o login e esta linha vira "cadastro offline", que é
    # exatamente o que ela é.
    #
    # Amplo de propósito: escrever o cache também pode falhar (disco cheio,
    # arquivo aberto no Excel, OneDrive segurando), e nenhuma dessas é razão
    # para o app não abrir.
    try:
        _sinc = cadastro.sincronizar(_token_ou_vazio(_pasta_dados()),
                                     _pasta_dados())
    except Exception as _e:
        _sinc = cadastro.Resultado(False, f"falha ao sincronizar: {_e}")

    # Os arquivos do painel do Saldo (config.yaml, mapping.yaml, MODELO.xlsx,
    # conciliacao_ofx.json) vêm da nuvem desde 17/11/2026 — sem eles o Saldo
    # de pagamentos, o Pagamentos do dia e a Conciliação não leem as contas.
    # Mesma regra da linha de cima: falhar aqui nunca impede o app de abrir.
    _avisos_painel = _sincronizar_painel(_token_ou_vazio(_pasta_dados()), _eu.admin)

    # ---------------- a moldura: barra em cima, menu à esquerda, painel
    #
    # Três faixas, e cada uma responde a uma pergunta diferente:
    #
    #   a barra azul   onde estou, o que procuro, o app está livre?
    #   o menu branco  para onde vou;
    #   o painel       o que estou fazendo agora.
    #
    # Antes eram duas, e a coluna da esquerda acumulava navegação, tema,
    # versão, usuário e estado do navegador. O estado do navegador era o pior
    # deles: é a informação que se procura ANTES de clicar noutra aba, e
    # ficava no ponto mais baixo da tela, longe dos itens do menu.
    barra = widgets.BarraTopo(root)
    barra.pack(side="top", fill="x")
    corpo, lateral, conteudo = widgets.moldura_da_janela(root)

    aba_ini = InicioFrame(conteudo)
    aba_sep = SepararFrame(conteudo)
    aba_anx = AnexarFrame(conteudo)
    # A cópia provisória da Anexar (entrega 5): a mesma tela, mais os
    # comprovantes que SOMAM um pagamento. NÃO tem navegador: divide o do
    # Anexar, como a Conferência e as outras (`DONO_DO_NAVEGADOR = False`).
    aba_anx2 = AnexarNovoFrame(conteudo, aba_anx)
    aba_conf = ConferenciaFrame(conteudo, aba_anx)
    # Aportes divide o navegador e a thread do Anexar, como a Conferência:
    # o Playwright síncrono só aceita uma thread, e um segundo Chrome
    # significaria um segundo login.
    aba_apt = AportesFrame(conteudo, aba_anx)
    aba_rel = RelatorioFrame(conteudo, aba_anx)
    aba_pag = PagamentosDiaFrame(conteudo, aba_anx)
    # Extratos Sicoob NÃO recebe o aba_anx: é outro site e outro login, então
    # tem navegador e thread próprios (ver extratos_frame.py).
    aba_ext = ExtratosSicoobFrame(conteudo)
    # O "Conferir agendamentos" da Remessa/Retorno abre o MESMO perfil do
    # Chrome do Sicoob: com os extratos rodando, os dois brigariam por ele.
    # (Quem mais pergunta é ligado depois de criar a aba Pagamentos do dia.)
    # Conciliação volta a dividir navegador e thread do Anexar: é o mesmo ERP,
    # e ele só aceita uma sessão por usuário.
    aba_con = ConciliacaoFrame(conteudo, aba_anx)
    # Pagamentos do dia divide navegador e thread do Anexar, como a Remessa e o
    # Saldo; recebe as duas abas para onde manda trabalho (Aportes e Remessa).
    aba_dia = TelaDoDiaFrame(conteudo, aba_anx)
    aba_dia.aba_aportes = aba_apt
    aba_dia.aba_remessa = aba_pag
    # Conciliação (29/10/2026): Baixar OFX e Provar saldos. Divide o navegador
    # do ERP (importar o OFX, ler as contas) e abre o Chrome do Sicoob e os
    # perfis do Inter — entra em todas as perguntas de "quem está no banco".
    aba_cdi = ConciliacaoDiaFrame(conteudo, aba_anx)
    # Pagamentos do dia lê o saldo do Sicoob no MESMO perfil do banco (uma
    # sessão só): ela pergunta aos Extratos e ao "Conferir agendamentos", e
    # este passa a perguntar às duas — só uma recusa a mais na Remessa, com o
    # nome de quem está usando o Sicoob (`LeitorSicoob.OCUPADO`). O Baixar
    # comprovantes também abre o perfil do Sicoob; a aba dele (`aba_bxc`) só
    # nasce mais abaixo, mas as perguntas só correm depois da janela montada.
    def _remessa_conferindo():
        return ("Remessa/Retorno — Conferir agendamentos"
                if aba_pag._agendamentos is not None and aba_pag._agendamentos.is_alive()
                else None)

    aba_dia.sicoob.outros_no_sicoob = lambda: aba_ext.ocupado() or (
        _sicoob_na_tela.baixar_comprovantes_no_sicoob(aba_bxc)) or (
        aba_dia.agendamentos.ocupado()) or aba_cdi.sicoob_ocupado() or (
        aba_dia.autenticar.ocupado()) or _remessa_conferindo()
    # O "Conferir agendamentos" da própria tela do dia (dono, 23/10/2026) abre o
    # MESMO perfil: pergunta a todos, inclusive ao saldo da própria aba.
    aba_dia.agendamentos.outros_no_sicoob = lambda: aba_ext.ocupado() or (
        _sicoob_na_tela.baixar_comprovantes_no_sicoob(aba_bxc)) or (
        aba_dia.sicoob.ocupado()) or aba_cdi.sicoob_ocupado() or (
        aba_dia.autenticar.ocupado()) or _remessa_conferindo()
    # A Prova de saldos (27/10/2026) abre o Chrome do Sicoob E os perfis do
    # Inter: pergunta a todos, inclusive ao Baixar comprovantes (Inter também).
    def _outros_que_a_conciliacao():
        return aba_ext.ocupado() or (
            _sicoob_na_tela.baixar_comprovantes_no_sicoob(aba_bxc)) or (
            aba_dia.sicoob.ocupado()) or aba_dia.agendamentos.ocupado() or (
            aba_dia.autenticar.ocupado()) or aba_acs.inter_em_uso() or (
            _remessa_conferindo())

    # Prova de saldos e Baixar OFX, as duas da aba Conciliação, perguntam a
    # todos e uma à outra (o mesmo Chrome do Sicoob e os mesmos perfis do Inter).
    aba_cdi.prova.outros_no_sicoob = lambda: _outros_que_a_conciliacao() or aba_cdi.ocupado()
    aba_cdi.outros_no_sicoob = _outros_que_a_conciliacao
    # O "Autenticar no banco" (29/10/2026) abre o MESMO perfil do Sicoob e os
    # perfis do Inter: pergunta a todos, como os outros da aba do dia.
    aba_dia.autenticar.outros_no_sicoob = lambda: aba_ext.ocupado() or (
        _sicoob_na_tela.baixar_comprovantes_no_sicoob(aba_bxc)) or (
        aba_dia.sicoob.ocupado()) or aba_dia.agendamentos.ocupado() or (
        aba_cdi.sicoob_ocupado()) or aba_acs.inter_em_uso() or _remessa_conferindo()

    def _sicoob_do_dia_ou_da_conciliacao():
        return aba_dia.sicoob_ocupado() or aba_cdi.sicoob_ocupado()

    aba_pag.sicoob_ocupado = lambda: aba_ext.ocupado() or _sicoob_do_dia_ou_da_conciliacao() or (
        _sicoob_na_tela.baixar_comprovantes_no_sicoob(aba_bxc))
    # Controle de aportes divide navegador e thread do Anexar: lê o MESMO ERP
    # (só GET). Só o admin edita abertura, proporção e apontamentos — a RLS
    # nega o resto; aqui só se apagam os botões.
    aba_cap = ControleAportesFrame(conteudo, aba_anx)
    aba_cap.liberar_edicao(_eu.admin)
    # Pagamentos do dia lê o Controle depois do Buscar (aviso de igualar e
    # quem são os sócios da conta-mãe no aporte de fora, dono 29/10/2026).
    aba_dia.ligar_controle(aba_cap)
    # Contratos usa o mesmo ERP: divide navegador e thread, como as outras.
    aba_ctr = ContratosFrame(conteudo, aba_anx)
    # Acessórias NÃO divide o navegador do escritório contábil (terceiro
    # site e terceiro login, ver acessorias/portal.py) — mas recebe o
    # aba_anx porque o bloco de guias dentro dela lança no MESMO ERP.
    aba_acs = AcessoriasFrame(conteudo, aba_anx)
    # Baixar Comprovantes tem navegador PRÓPRIO, como os Extratos Sicoob: são
    # os sites dos bancos, com login e sessão que não têm nada a ver com o ERP.
    # O cadastro de contas é o mesmo `contas_sicoob.json` que os Extratos leem
    # — a tela não descobre isso sozinha, recebe de quem a monta.
    def _mapa_das_contas():
        from extratos_sicoob import sicoob_contas as _sc

        return _sc.carregar()

    aba_bxc = ComprovantesFrame(conteudo, _mapa_das_contas)
    # O contrário da pergunta da tela do dia: Extratos e Baixar comprovantes
    # recusam começar enquanto ela lê o saldo no MESMO perfil do Sicoob.
    aba_ext.sicoob_ocupado = _sicoob_do_dia_ou_da_conciliacao
    aba_bxc.sicoob_ocupado = _sicoob_do_dia_ou_da_conciliacao
    # A Prova e o Baixar OFX (Conciliação) e o "Autenticar no banco" (29/10/2026)
    # abrem os perfis do Inter.
    aba_bxc.inter_ocupado = lambda: aba_cdi.sicoob_ocupado() or aba_dia.autenticar.ocupado() or (
        aba_acs.inter_em_uso())
    # Os extratos do Inter do mês (Acessórias, 29/10/2026) abrem os mesmos perfis.
    aba_acs.inter_ocupado = lambda: aba_cdi.sicoob_ocupado() or aba_dia.autenticar.ocupado() or (
        _sicoob_na_tela.baixar_comprovantes_no_sicoob(aba_bxc))
    # "anx2" ANTES de "anx": o `_sair` fecha na ordem deste dicionário, e a
    # cópia precisa soltar a thread que espera na janela de dúvidas dela antes
    # de o dono fechar o Chrome.
    quadros = {"ini": aba_ini, "sep": aba_sep, "anx2": aba_anx2, "anx": aba_anx,
               "conf": aba_conf, "apt": aba_apt, "rel": aba_rel,
               "pag": aba_pag, "ext": aba_ext, "con": aba_con,
               "ctr": aba_ctr, "acs": aba_acs, "bxc": aba_bxc,
               "dia": aba_dia, "cdi": aba_cdi, "cap": aba_cap}
    atual = {"nome": None}
    itens = {}

    # ---------------- o que este papel enxerga
    # As abas continuam todas CONSTRUÍDAS, inclusive as que não vão aparecer:
    # metade delas divide o navegador e a thread do Anexar (Conferência,
    # Aportes, Relatório, Remessa, Conciliação, Contratos), e deixar de criar
    # umas e não outras mexeria nessa fiação por um motivo que é só de menu.
    #
    # E esconder não é o que protege: quem nega o dado é a RLS, que julga o
    # token a cada chamada. O menu enxuto existe para o aprovador — que entra
    # para conferir e liberar a remessa do dia — não ter na frente nove
    # rotinas que ele não vai rodar, numa tela que mexe com pagamento.
    _permitidas = usuarios.abas_do_papel(_eu.papel, quadros.keys())

    def _pode(chave: str) -> bool:
        return chave in _permitidas

    def mostrar(nome: str):
        if atual["nome"] == nome:
            return
        for f in quadros.values():
            f.pack_forget()
        quadros[nome].pack(fill="both", expand=True)
        atual["nome"] = nome
        for n, it in itens.items():
            try:
                it.ativar(n == nome)
            except tk.TclError:
                pass
        # Uma aba dentro de um grupo fechado ficaria selecionada e invisível na
        # barra: abre o grupo para o destaque ter onde aparecer.
        for gnome, g in grupos.items():
            if nome in g["itens"] and not g["aberto"]:
                _alternar(gnome)
        # O Início conta o que as outras telas fizeram, e o que elas fizeram
        # muda enquanto ele está escondido. Recontar na hora de mostrar é
        # barato (lê um arquivo local) e evita um número velho na primeira
        # tela do app — que é justamente onde ele mais parece verdade.
        atualizar = getattr(quadros[nome], "ao_abrir", None)
        if atualizar is not None:
            try:
                atualizar()
            except Exception:                             # noqa: BLE001
                pass                     # tela de resumo não derruba o app
        # `after_idle`: a aba acabou de ser empacotada e ainda não tem
        # geometria, e é a geometria que decide qual campo é o de cima.
        root.after_idle(lambda: _focar_primeiro(quadros[nome]))

    # Para onde a aba Pagamentos do dia leva o trabalho que manda adiante.
    # Devolve se mostrou: sem a aba no papel de quem entrou, a tela do dia não
    # entrega nada a ela (a pessoa não veria o que chegou).
    def _abrir_se_pode(chave: str) -> bool:
        if not _pode(chave):
            return False
        mostrar(chave)
        return True

    # O link "Prova de saldos → aba Conciliação" de Pagamentos do dia.
    aba_dia.ir_para_conciliacao = lambda: _abrir_se_pode("cdi")

    aba_dia.abrir_aportes = lambda: _abrir_se_pode("apt")
    aba_dia.abrir_remessa = lambda: _abrir_se_pode("pag")

    def _focar_primeiro(quadro):
        try:
            widgets.focar_primeiro_campo(quadro)
        except tk.TclError:
            pass                         # aba fechando enquanto o idle rodava

    # Ícone e nome ficam guardados separados porque o lugar do ícone é também
    # onde entra a marca de "esta aba está trabalhando agora" (ver `_pulso`).
    nomes: dict[str, str] = {}

    def _item(pai, chave: str, icone: str, texto: str, recuo: int = 0):
        if not _pode(chave):
            return
        it = widgets.ItemMenu(pai, texto, icone=icone, recuo=recuo,
                              comando=lambda: mostrar(chave))
        it.pack(fill="x")
        itens[chave] = it
        nomes[chave] = texto

    if _pode("ini"):
        lateral.secao("Visão geral")
        _item(lateral.corpo, "ini", "▦", "Início")
    # O rótulo de seção sem nenhum item embaixo fica pior do que a seção
    # inteira ausente: parece que as abas sumiram, e não que elas não são
    # desta pessoa.
    if any(_pode(c) for c in ("bxc", "sep", "anx", "conf", "apt")):
        lateral.secao("Comprovantes")
    # Os rótulos encurtaram junto com a coluna: "Anexar Comprovantes" dentro
    # de um menu chamado COMPROVANTES repetia a palavra em duas alturas.
    # "Baixar" antes de "Separar" e "Anexar" porque é a ordem do dia: os
    # comprovantes chegam do banco, depois são separados, depois anexados.
    for _chave, _icone, _texto in (("bxc", "⬇", "Baixar Comprovantes"),
                                   ("sep", "✂", "Separar e Renomear"),
                                   ("anx", "📎", "Anexar"),
                                   ("conf", "✅", "Conferência"),
                                   ("apt", "💰", "Aportes")):
        _item(lateral.corpo, _chave, _icone, _texto)

    # ---- grupos que abrem e fecham
    # As rotinas de fechamento são muitas para uma lista plana, e cada uma se
    # usa num ritmo diferente: as diárias todo dia, as mensais uma vez por mês.
    # O grupo aberto/fechado fica em preferencias.json — quem só faz o diário
    # não reabre o mensal toda vez.
    grupos: dict[str, dict] = {}
    prefs_grupos = prefs.get("grupos") or {}

    def _alternar(nome: str, salvar: bool = True):
        g = grupos[nome]
        g["aberto"] = not g["aberto"]
        if g["aberto"]:
            g["corpo"].pack(fill="x", after=g["cabecalho"])
        else:
            g["corpo"].pack_forget()
        g["cabecalho"].configure(text=g["titulo"](g["aberto"]))
        if salvar:
            prefs.setdefault("grupos", {})[nome] = g["aberto"]
            _salvar_prefs(prefs)

    def _grupo(nome: str, rotulo: str, itens_do_grupo):
        itens_do_grupo = tuple(t for t in itens_do_grupo if _pode(t[0]))
        if not itens_do_grupo:
            return                       # grupo sem item nenhum não aparece
        titulo = lambda aberto: f"{'▾' if aberto else '▸'}  {rotulo}"  # noqa: E731
        # Continua sendo um Button — ele abre e fecha o grupo, e trocar por um
        # Label com bind de clique tiraria o item do Tab e do Espaço. O que
        # muda é o ESTILO: chapado e miúdo, para DIÁRIO e MENSAL parecerem os
        # rótulos de seção que estão logo acima deles, e não itens clicáveis
        # do mesmo nível das abas que eles agrupam.
        #
        # Até 02/09/2026 estes dois cabeçalhos eram as ÚNICAS paradas de Tab da
        # coluna: o `ItemMenu` não entrava no foco, então o teclado abria e
        # fechava os grupos sem alcançar uma só das doze telas (hoje quinze). A
        # regra escrita aqui valia para o cabeçalho e era desmentida logo
        # abaixo; agora o item também entra no Tab, e o Tab percorre a coluna
        # inteira na ordem em que ela é lida.
        cab = ttk.Button(lateral.corpo, style="Grupo.Toolbutton",
                         command=lambda: _alternar(nome))
        cab.pack(fill="x", pady=px((12, 2)), padx=px((10, 8)))
        corpo_g = tk.Frame(lateral.corpo, background=widgets.cores()["cartao"],
                           highlightthickness=0)
        grupos[nome] = {"cabecalho": cab, "corpo": corpo_g, "titulo": titulo,
                        "aberto": False,
                        "itens": [c for c, _, _ in itens_do_grupo]}
        # O recuo é o que diz "estes pertencem àquele": sem ele, fechar o
        # grupo era a única pista de que existia um grupo.
        for chave, icone, texto in itens_do_grupo:
            _item(corpo_g, chave, icone, texto, recuo=10)
        cab.configure(text=titulo(False))
        if prefs_grupos.get(nome, True):          # por padrão, abertos
            _alternar(nome, salvar=False)

    # Os rótulos dizem o que a aba FAZ hoje, e não o que ela fazia quando
    # nasceu: "Remessa/Retorno" gera a planilha do dia e também a remessa e o
    # retorno CNAB, e "Saldo de pagamentos" existe para dizer quanto falta em
    # cada conta para os pagamentos do dia fecharem.
    _grupo("diario", "DIÁRIO", (("dia", "🧾", "Pagamentos do dia"),
                                ("pag", "🗓", "Remessa/Retorno"),
                                ("con", "⚖", "Saldo de pagamentos"),
                                # Depois do 9º item: os Ctrl+1..9 de antes não mudam.
                                ("cdi", "🔁", "Conciliação"),
                                ("cap", "🤝", "Controle de aportes")))
    _grupo("mensal", "MENSAL", (("rel", "📊", "Relatório Mensal"),
                                ("ext", "🏦", "Extratos Sicoob"),
                                ("ctr", "📑", "Contratos"),
                                ("acs", "📤", "Acessorias"),
                                # Provisória, e por isso a ÚLTIMA do menu: no
                                # meio, empurraria o Ctrl+1..9 das outras.
                                ("anx2", "📎", "Anexar (novo)")))

    # ---------------- canto direito da barra: navegador, versão, quem entrou
    chip = widgets.ChipStatus(barra.direita)
    chip.pack(side="left", padx=px((0, 18)), pady=px(14))
    # Ao lado do chip, porque é a resposta à pergunta que o chip levanta:
    # "ocupado — e eu, faço o quê?". Abre uma aba SUA no mesmo Chrome; o
    # robô segue na dele (ver `AnexarFrame.abrir_minha_aba`).
    b_minha_aba = widgets.Botao(barra.direita, "↗  Minha aba no ERP",
                                papel="barra",
                                command=aba_anx.abrir_minha_aba,
                                padx=px(10), pady=px(4))
    b_minha_aba.pack(side="left", padx=px((0, 18)), pady=px(12))
    widgets.Dica(b_minha_aba, "Abre uma aba sua no Chrome do app, para "
                              "usar o Mais Controle enquanto ele trabalha")
    if _v_tela:
        # O número inteiro, que é o que diz se esta máquina já pegou a versão
        # liberada (ver `_versao_na_tela`).
        _lbl_versao = ttk.Label(barra.direita, text=_v_tela,
                                style="BarraTenue.TLabel")
        _lbl_versao.pack(side="left", padx=px((0, 16)), pady=px(14))
    widgets.Avatar(barra.direita, _eu.email).pack(side="left", pady=px(11))
    _lbl_quem = ttk.Label(barra.direita, text=_eu.primeiro_nome[:22],
                          style="Barra.TLabel")
    _lbl_quem.pack(side="left", padx=px((8, 0)), pady=px(14))
    # O papel na dica, e não na barra: ele importa no dia em que alguém
    # estranha uma aba que não está lá, e nos outros 364 seria ruído.
    if _eu.papel:
        widgets.Dica(_lbl_quem, f"{_eu.email} — {_eu.papel}")

    # ---------------- rodapé do menu: usuários (admin), tema e cadastro
    # No rodapé, e não na lista de abas: administrar quem entra não é uma
    # rotina do dia — fica junto do tema e da versão, que são as outras coisas
    # que se mexe de vez em quando.
    if _eu.admin:
        aba_usr = UsuariosFrame(conteudo,
                                lambda: _token_ou_vazio(_pasta_dados()), _eu)
        quadros["usr"] = aba_usr
        _permitidas = _permitidas + ("usr",)
        _item(lateral.rodape, "usr", "👥", "Usuários")
        ttk.Frame(lateral.rodape, height=widgets.px(10)).pack()

    ttk.Label(lateral.rodape, text="TEMA", style="MenuSecao.TLabel"
              ).pack(anchor="w", pady=px((0, 3)))
    combo_tema = ttk.Combobox(lateral.rodape, state="readonly", width=19,
                              values=["Automático (sistema)", "Claro", "Escuro"])
    _ordem = ["auto", "claro", "escuro"]
    combo_tema.current(_ordem.index(escolha_tema)
                       if escolha_tema in _ordem else 0)
    combo_tema.pack(anchor="w", pady=px((0, 8)))
    # Cadastro velho não impede o app de rodar, mas quem está conferindo um
    # fechamento precisa saber que a conta nova cadastrada hoje pode não estar
    # aqui. Sem este aviso, "usando a cópia" é indistinguível de "tudo certo".
    #
    # A referência fica guardada porque o "Atualizar contas" sincroniza de
    # novo: sem ela, a pílula continuaria dizendo "offline" depois de uma
    # sincronização que deu certo.
    def _estado_da_pilula(res):
        if res.usando_copia:
            return "⚠  cadastro offline", "atencao"
        return "✓  cadastro sincronizado", "ok"

    _pilula_cadastro = widgets.Pilula(lateral.rodape,
                                      *_estado_da_pilula(_sinc))
    _pilula_cadastro.pack(anchor="w")
    # Logo abaixo da pílula: é a resposta a ela ("offline — e agora?") e o
    # único lugar que relê as contas do ERP para TODAS as abas de uma vez.
    # Antes, cada aba buscava a sua lista, e a conta incluída numa era
    # esquecida na outra (ver `nuvem/contas_central.py`).
    b_atualizar_contas = widgets.Botao(
        lateral.rodape, "⟳  Atualizar contas", papel="neutro",
        command=lambda: _atualizar_contas("botao"),
        padx=px(10), pady=px(4))
    b_atualizar_contas.pack(anchor="w", pady=px((6, 0)))
    widgets.Dica(b_atualizar_contas,
                 "Relê o cadastro e as contas do ERP, pergunta pelas contas "
                 "novas e avisa as abas")
    # A versão aparece UMA vez, na barra de cima (pedido do dono, 29/10/2026);
    # a do pé do menu saiu.

    def aplicar_tema(escolha: str):
        efetivo = tema_efetivo(escolha)
        if sv_ttk:
            sv_ttk.set_theme(efetivo)
        # Depois do sv-ttk, nunca antes: trocar de tema recria o tema do ttk
        # inteiro e apaga todo estilo nomeado configurado até aqui.
        widgets.aplicar_estilos(efetivo == "dark")
        widgets.barra_de_titulo(root, efetivo == "dark")
        try:                             # fundo da janela na cor exata do tema
            root.configure(background=widgets.cores()["fundo"])
        except tk.TclError:
            pass
        escuro = efetivo == "dark"
        for f in quadros.values():
            try:
                f.aplicar_cores(escuro)
            except Exception:
                pass

    def trocar_tema(_=None):
        nova = _ordem[combo_tema.current()]
        prefs["tema"] = nova
        _salvar_prefs(prefs)
        aplicar_tema(nova)

    combo_tema.bind("<<ComboboxSelected>>", trocar_tema)

    # ---------------- onde o trabalho está acontecendo
    # Dez abas dividem UM navegador (o ERP aceita uma sessão por usuário), e
    # até aqui isso só aparecia quando já era tarde: a pessoa clicava numa
    # segunda aba e levava o aviso "Navegador ocupado". A barra de cima agora
    # responde a pergunta ANTES do clique — a aba que trabalha troca o ícone
    # por ●, e o chip diz o que ela está fazendo.
    por_frame = {id(f): n for n, f in quadros.items()}
    _reticencias = ("", ".", "..", "...")
    pulso = {"i": 0}

    def _quem_trabalha() -> tuple[str | None, str]:
        """(aba que está com um navegador, o que ela está fazendo)."""
        for pergunta in (
                # o navegador do ERP, dividido por oito abas...
                lambda: (por_frame.get(id(aba_anx.dona_ocupada())),
                         aba_anx.ocupado()),
                # ...o do Sicoob, que é processo e login à parte...
                lambda: ("ext", aba_ext.ocupado()),
                lambda: ("bxc", aba_bxc.ocupado()),
                lambda: ("dia", aba_dia.sicoob_ocupado()),
                lambda: ("cdi", aba_cdi.sicoob_ocupado()),
                # ...e o do portal do escritório, pelo mesmo motivo
                lambda: ("acs", aba_acs.ocupado()),
                # A Separar não tem navegador nenhum — o trabalho dela é OCR e
                # disco. Entra aqui mesmo assim porque um PDF de 107 páginas
                # leva minutos, e a aba que não responde parece parada: o ●
                # diz ONDE o trabalho está, e não só quem segurou o Chrome.
                # Vem por último para nunca disputar o sinal com quem está com
                # um navegador na mão, que é a informação mais cara.
                lambda: ("sep", aba_sep.ocupado())):
            try:
                chave, tarefa = pergunta()
            except Exception:
                continue                 # aba sem o método: só não sinaliza
            if tarefa:
                return chave, tarefa
        return None, ""

    def _pulso():
        chave, tarefa = _quem_trabalha()
        for n, it in itens.items():
            try:
                it.trabalhando(n == chave)
            except tk.TclError:
                pass
        if tarefa:
            pulso["i"] = (pulso["i"] + 1) % len(_reticencias)
            chip.definir(f"{tarefa}{_reticencias[pulso['i']]}", True)
        else:
            pulso["i"] = 0
            chip.definir("Navegador livre", False)
        root.after(600, _pulso)

    def _enter_aciona(_ev=None):
        """Enter num campo de texto dispara o passo principal da aba.

        Só a partir de um Entry, e nunca de um Text: o registro ocupa metade
        da tela em seis abas, e Enter ali é quebra de linha para quem leu o
        resultado — não é ordem para começar meia hora de trabalho no ERP."""
        try:
            foco = root.focus_get()
        except (KeyError, tk.TclError):
            return
        if not isinstance(foco, ttk.Entry) or isinstance(foco, ttk.Combobox):
            return
        quadro = quadros.get(atual["nome"])
        # O bind é global (`bind_all`), então o campo com o foco pode estar
        # numa janela de diálogo — a de dúvidas, a de escolher contrato. Enter
        # ali é para o diálogo, não para a aba atrás dele. O caminho do widget
        # no Tk é hierárquico, e conferi-lo é o teste exato de "está dentro".
        if quadro is None or not str(foco).startswith(f"{quadro}."):
            return
        # Janela `Toplevel(aba)` tem o caminho DENTRO do da aba: o Enter no
        # campo "Motivo" do Painel do dia disparava uma busca nova por trás e
        # jogava fora o que estava apurado (23/12/2026).
        if foco.winfo_toplevel() is not root:
            return
        # `acao_enter` quando a aba quer nomear o que o Enter faz (nos Aportes
        # é "adicionar à lista", e não o passo 1, que fala com o ERP); senão
        # `b1` nas abas de passos numerados e `btn` nas de ação única.
        # Aba sem nenhum dos três simplesmente não responde ao Enter.
        for nome_attr in ("acao_enter", "b1", "btn"):
            b = getattr(quadro, nome_attr, None)
            if b is not None and str(b.cget("state")) == "normal":
                b.invoke()
                return

    root.bind_all("<Return>", _enter_aciona)
    # Ctrl+K é o atalho que a própria barra anuncia no texto do campo. Vai no
    # `bind_all` para valer com o foco em qualquer lugar — inclusive dentro de
    # um campo de texto, que é de onde ele mais se usa.
    root.bind_all("<Control-k>", barra.focar_busca)
    root.bind_all("<Control-K>", barra.focar_busca)

    # ---------------- o menu pelo teclado
    # O `widgets.ItemMenu` passou a entrar no Tab (antes só escutava o clique,
    # e quem usa só o teclado alcançava DIÁRIO e MENSAL sem alcançar nenhuma
    # das quinze telas do menu). Tab percorre a coluna; estes atalhos
    # são o caminho DIRETO — quinze telas atrás de quinze Tabs é alcançável, não é
    # usável.
    #
    # A ordem é a do menu, e sai do próprio `itens`: o `_item` insere na ordem
    # em que monta a coluna, e dicionário do Python preserva a ordem de
    # inserção. Uma segunda lista escrita à mão divergiria no primeiro dia em
    # que alguém trocasse duas abas de lugar — e divergiria em silêncio, com o
    # Ctrl+3 abrindo a quarta tela.
    #
    # Vai no `bind_all` como o Ctrl+K, e pelo mesmo motivo: o atalho tem de
    # valer com o foco em qualquer lugar da janela.
    def _telas() -> list:
        return list(itens)

    def _foco_num_text() -> bool:
        """O foco está dentro de um `tk.Text`?

        Ali o Tab é do EDITOR. O Tk já liga `<Control-Tab>` da classe Text à
        navegação de foco, e essa ligação roda antes desta; sem a pergunta, um
        Ctrl+Tab dentro do registro moveria o foco E trocaria de aba, o que
        deixa a pessoa noutra tela sem ter pedido."""
        try:
            return isinstance(root.focus_get(), tk.Text)
        except (KeyError, tk.TclError):
            return False

    def _ir_para(indice: int):
        telas = _telas()
        if 0 <= indice < len(telas):
            mostrar(telas[indice])

    def _vizinha(passo: int):
        telas = _telas()
        if not telas:
            return
        try:
            onde = telas.index(atual["nome"])
        except ValueError:
            onde = 0                     # nenhuma aberta ainda: começa do topo
        mostrar(telas[(onde + passo) % len(telas)])

    def _atalho_numero(ev=None):
        # Ctrl+1..9 alcançam as NOVE primeiras telas do menu. Não há Ctrl+0 nem
        # Ctrl+10: dez teclas de dígito para quinze telas (dezesseis com a de
        # Usuários, do admin) escolheria quais ficam de fora sem critério
        # nenhum. Da décima em diante é o Ctrl+Tab.
        try:
            _ir_para(int(ev.keysym) - 1)
        except (AttributeError, ValueError):
            pass
        return "break"

    def _proxima(_ev=None):
        if _foco_num_text():
            return None                  # o Ctrl+Tab é do editor, não do menu
        _vizinha(1)
        return "break"

    def _anterior(_ev=None):
        if _foco_num_text():
            return None
        _vizinha(-1)
        return "break"

    for _n in range(1, 10):
        root.bind_all(f"<Control-Key-{_n}>", _atalho_numero)
    root.bind_all("<Control-Tab>", _proxima)
    root.bind_all("<Control-Shift-Tab>", _anterior)
    # Sem `<Control-ISO_Left_Tab>`: e keysym do X11, e o Tk 8.6 do Python 3.11
    # (o do exe) recusa com `bad event type or keysym` NA ABERTURA — foi a
    # v2.0.161. O app e so Windows, e la Shift+Tab chega como <Shift-Tab>.
    # Quem cobre isto e tests/test_atalhos_do_app.py.
    # A busca da barra é um "ir para uma tela", e é AQUI que ela ganha para
    # onde ir. Depois do menu montado, de propósito: a lista sai de `itens`, que
    # já respeita o papel de quem entrou — a busca não leva ninguém a uma tela
    # que o menu dessa pessoa não mostra. E o comando é o `acionar` do próprio
    # `ItemMenu`, que é o mesmíssimo caminho do clique: `mostrar` faz mais coisa
    # que trocar de quadro (abre o grupo fechado, chama o `ao_abrir` da aba, põe
    # o foco no primeiro campo), e uma segunda porta para a mesma tela seria
    # uma segunda chance de esquecer um desses passos.
    barra.definir_telas((it.texto(), it.acionar) for it in itens.values())
    aba_ini.definir_navegacao(mostrar)

    aplicar_tema(escolha_tema)
    # "ini" para quase todo mundo; para um papel que não a alcance, a
    # primeira que ele alcança. Abrir numa aba que o menu não mostra deixaria
    # o app com a tela de um item inexistente selecionado.
    mostrar("ini" if _pode("ini") else next(iter(_permitidas), "ini"))
    _pulso()

    def _sair():
        # Um `fechar()` que levanta não pode impedir o outro nem o destroy():
        # a janela ficaria aberta e sem resposta, e o jeito de sair viraria o
        # Gerenciador de Tarefas — que é justamente o que deixa Chrome órfão.
        #
        # Percorre TODAS as abas em vez de uma tupla escrita à mão. São TRÊS
        # navegadores (o do ERP, o do Sicoob e o do portal contábil), e a lista
        # fixa citava dois: o Chrome da aba Acessórias sobrevivia ao fechar do
        # app, com a sessão do escritório aberta, esperando o Gerenciador de
        # Tarefas. A barra lateral já pergunta às três se estão ocupadas
        # (`_quem_trabalha`) — quem sabe quem existe é o `quadros`, e não uma
        # tupla que a próxima aba com navegador próprio vai esquecer de novo.
        #
        # Com uma rotina rodando, pergunta ANTES de fechar qualquer coisa
        # (19/11/2026), padrão NÃO: o X no meio de um lote não avisava nada.
        try:
            _pergunta = util.pergunta_ao_fechar(_quem_trabalha()[1])
        except Exception:
            _pergunta = ""               # a pergunta nunca impede de sair
        if _pergunta and not messagebox.askyesno("Fechar o app", _pergunta,
                                                 default="no", parent=root):
            return
        for _quadro in quadros.values():
            _fechar = getattr(_quadro, "fechar", None)
            if _fechar is None:
                continue                 # aba sem navegador: nada a fechar
            try:
                _fechar()
            except Exception:
                pass
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", _sair)

    # ---------------- conta nova no Mais Controle
    #
    # Roda DEPOIS de a janela existir e ANTES de qualquer aba abrir o Chrome.
    # A ordem e a unica defesa contra a sessao unica do ERP: o login por API
    # derruba a do navegador, e na abertura ainda nao ha navegador. Se a
    # pessoa abrir uma aba enquanto isto roda, o pior que acontece e aquela
    # aba refazer o login sozinha, que ela ja sabe fazer desde 18/08.
    #
    # Em thread, e engolindo tudo: conferencia opcional nao pode atrasar nem
    # impedir a abertura. E a mesma regra que protege o `sincronizar`.
    # O diagnostico desta conferencia. Era um `open(..., "a")` deste bloco so,
    # escrevendo a mensagem crua no MESMO `diagnostico.log` que todo o resto ja
    # usa - sem data, sem hora e sem dizer de onde a linha vinha, no meio de um
    # arquivo em que as demais nascem com prefixo. `util.log()` pendura a linha
    # no `RotatingFileHandler` de sempre, com o formato de sempre, e o texto das
    # mensagens nao muda; o arquivo e o mesmo (`util.pasta_base()` e a pasta do
    # exe congelado e a raiz rodando como script, igual ao `_pasta_dados()`).
    #
    # "contas_novas" e nao `__name__`: aqui `__name__` e "comprovantes_app"
    # (ou "__main__", rodando como script), e quem le o log depois quer saber
    # que a linha e da conferencia de contas, e nao da moldura da janela.
    #
    # `.info` e nao o logger inteiro porque `_anotar` continua sendo CHAMAVEL:
    # ele e passado adiante como `log=` para `contas_central.ler_do_erp`.
    _anotar = util.log("contas_novas").info

    # A mesma rodada serve a abertura e ao botao "Atualizar contas" do menu:
    # ler as contas do ERP UMA vez, guardar num lugar so (`contas_central`) e
    # perguntar numa janela so o que falta no cadastro e no painel do Saldo.
    # O que muda entre as duas e a thread: na abertura ainda nao ha Chrome, e
    # uma thread comum basta; no botao pode haver, e o login por API derruba
    # a sessao dele - entao a rodada vai para a thread do navegador
    # (`aba_anx.submeter`), que e a unica que pode refazer o login do Chrome.
    #
    # UMA rodada por vez, venha de onde vier. Duas ao mesmo tempo seriam dois
    # logins por API no ERP (cada um derruba a sessao do outro) e duas janelas
    # perguntando pelas MESMAS contas - quem respondesse as duas cadastraria
    # em dobro. Trava e nao bool: a abertura pergunta de uma thread comum e o
    # botao da thread da interface, e o "ver se esta livre e marcar" tem de
    # ser um passo so. Vale do comeco da rodada ate a janela fechar.
    _rodada_de_contas = threading.Lock()

    def _sinc_na_tela(sinc):
        """Na thread da interface: pilula com o resultado e abas avisadas."""
        from nuvem import contas_central
        try:
            _pilula_cadastro.definir(*_estado_da_pilula(sinc))
        except Exception as e:                            # noqa: BLE001
            _anotar(f"conferencia de contas (pilula): {e}")
        contas_central.avisar_abas(quadros, log=_anotar)

    def _perguntar(pend, empresas, token, crus):
        """Na thread da interface: a janela unica e a gravacao.

        Nao solta a trava da rodada: quem chamou solta, no `finally` dele."""
        from nuvem import contas_central, contas_novas_dialogo
        pasta = _pasta_dados()
        try:
            respostas = contas_novas_dialogo.perguntar(
                root, pend, empresas,
                conferir_painel=contas_central.conferidor_do_painel(
                    util.pasta_base()))
            if not respostas:
                return
            # O painel mora na nuvem desde 17/11/2026 e só o administrador o
            # sobe: incluído aqui por outra pessoa, a sincronia seguinte o
            # trocaria pelo da nuvem e a conta sumiria do Saldo (revisão de
            # dinheiro). O cadastro continua valendo para todos.
            so_admin = ""
            if respostas.painel and not _eu.admin:
                respostas.painel = []
                so_admin = ("O painel do Saldo NÃO mudou: só o administrador "
                            "inclui conta no painel (ele vale para todas as "
                            "máquinas). Peça a ele.")
                if not respostas:
                    messagebox.showinfo("Contas", so_admin)
                    return
            recado = contas_central.aplicar(token, respostas, crus,
                                            pasta_painel=util.pasta_base())
            if so_admin:
                recado = "\n".join(p for p in (recado, so_admin) if p)
        except Exception as e:                            # noqa: BLE001
            _anotar(f"conferencia de contas (gravacao): {e}")
            messagebox.showerror(
                "Contas",
                widgets.recado_de_erro(e, "Não deu para atualizar as contas."))
            return

        # O cadastro acabou de mudar na nuvem: sincroniza de novo para as
        # abas lerem a conta nova ja nesta sessao, e nao so na proxima
        # abertura. Thread comum (nao toca navegador), volta pela `after`.
        def _depois():
            try:
                sinc = cadastro.sincronizar(token, pasta)
            except Exception as e:                        # noqa: BLE001
                sinc = cadastro.Resultado(False, f"falha ao sincronizar: {e}")
            # O painel pode ter ganho a conta nova: sobe (admin) já agora.
            avisos = _sincronizar_painel(token, _eu.admin)
            root.after(0, lambda: _sinc_na_tela(sinc))
            root.after(0, lambda: _mostrar_avisos_do_painel(root, avisos))
        threading.Thread(target=_depois, daemon=True).start()
        messagebox.showinfo("Contas", recado)

    def _perguntar_na_abertura(pend, empresas, token, crus):
        try:
            _perguntar(pend, empresas, token, crus)
        finally:
            _rodada_de_contas.release()

    def _abertura():
        """Thread comum, na abertura: antes de existir qualquer Chrome.

        Calada quando o ERP nao responde, como sempre foi: na abertura
        ninguem pediu nada, e o botao do menu e quem diz o que houve."""
        from nuvem import contas_central, contas_novas
        if not _rodada_de_contas.acquire(blocking=False):
            _anotar("conferencia de contas: outra rodada em curso; pulei.")
            return
        entregue = False
        try:
            pasta = _pasta_dados()
            token = _token_ou_vazio(pasta)
            if not token:
                _anotar("conferencia de contas: sem sessao da nuvem; pulei.")
                return
            crus = contas_central.ler_do_erp(pasta, log=_anotar)
            # A lista nova vale para as abas mesmo sem nada a perguntar (o
            # Relatorio Mensal a mostra ja na primeira visita). Pela `after`:
            # aqui e thread comum, e as abas mexem em Tk.
            root.after(0, lambda: contas_central.avisar_abas(quadros,
                                                             log=_anotar))
            # Na abertura, so o que falta no CADASTRO abre a janela; o que
            # falta so no painel fica para o botao "Atualizar contas" (ver
            # `contas_central.pendencias_da_abertura`).
            # Com o cadastro da nuvem, a conta que so mudou de NOME no ERP
            # vira correcao do nome, e nao "conta nova" (que levava 409).
            pend = contas_central.pendencias_da_abertura(
                contas_central.pendencias(
                    crus, pasta, util.pasta_base(),
                    cadastradas=contas_novas.contas_cadastradas(token)))
            if not pend:
                return
            empresas = contas_novas.empresas(token)
            root.after(0, lambda: _perguntar_na_abertura(pend, empresas,
                                                         token, crus))
            entregue = True              # a trava agora e da janela
        except Exception as e:                            # noqa: BLE001
            _anotar(f"conferencia de contas: {e}")
        finally:
            if not entregue:
                _rodada_de_contas.release()

    def _fim_do_botao(sinc, pend, empresas, token, crus, erro):
        """Na thread da interface: mostra o resultado e religa o botao.

        O botao religa e a trava solta no `finally`, inclusive em erro:
        presos, o unico jeito de tentar de novo seria fechar o app."""
        try:
            # A sincronizacao do cadastro pode ter dado certo mesmo quando o
            # resto falhou: a pilula e as abas ficam sabendo de qualquer jeito.
            if sinc is not None:
                _sinc_na_tela(sinc)
            if erro is not None:
                messagebox.showerror(
                    "Contas", widgets.recado_de_erro(
                        erro, "Não deu para atualizar as contas."))
                return
            if not crus:
                # Lista vazia e o ERP que nao respondeu, nunca "zero contas"
                # - dizer "nenhuma conta nova" aqui seria confirmar o que
                # ninguem conferiu.
                messagebox.showwarning(
                    "Contas", "Não consegui ler as contas do ERP agora. As "
                              "abas seguem com a lista de antes — o motivo "
                              "está no diagnóstico.")
                return
            if pend:
                _perguntar(pend, empresas, token, crus)
            else:
                messagebox.showinfo(
                    "Contas", "Nenhuma conta nova. As abas já estão com a "
                              "lista de agora.")
        finally:
            _rodada_de_contas.release()
            try:
                b_atualizar_contas.configure(state="normal")
            except tk.TclError:
                pass                     # janela fechada no meio da rodada

    def _t_atualizar():
        """Na thread do navegador (`aba_anx.submeter`): nada de tela aqui."""
        from nuvem import contas_central, contas_novas
        sinc = pend = empresas = crus = None
        token = ""
        erro = None
        try:
            pasta = _pasta_dados()
            token = _token_ou_vazio(pasta)
            try:
                sinc = cadastro.sincronizar(token, pasta)
            except Exception as e:                        # noqa: BLE001
                sinc = cadastro.Resultado(False, f"falha ao sincronizar: {e}")
            crus = contas_central.ler_do_erp(pasta, log=_anotar)
            # O login por API acima derruba a sessao do Chrome do app, SE
            # houver um aberto. Refaz o login dele aqui, como a aba do Saldo
            # faz (`ConciliacaoFrame._revalidar_navegador_aberto`); falhar
            # nisso nao estraga a rodada - a proxima aba passa pelo login.
            cli = aba_anx.mc
            if cli is not None:
                try:
                    if cli.vivo():
                        cli.garantir_login()
                except Exception as e:                    # noqa: BLE001
                    _anotar(f"conferencia de contas: o login do navegador "
                            f"nao foi refeito ({e})")
            pend = (contas_central.pendencias(
                crus, pasta, util.pasta_base(),
                cadastradas=contas_novas.contas_cadastradas(token))
                if crus else [])
            if pend:
                if not token:
                    raise RuntimeError("Há contas novas, mas o app está sem "
                                       "sessão da nuvem para cadastrá-las. "
                                       "Entre de novo e tente outra vez.")
                empresas = contas_novas.empresas(token)
        except Exception as e:                            # noqa: BLE001
            _anotar(f"conferencia de contas (botao): {e}")
            erro = e
        root.after(0, lambda: _fim_do_botao(sinc, pend, empresas, token,
                                            crus, erro))

    def _atualizar_contas(origem: str):
        """`origem` e "abertura" (thread comum) ou "botao" (thread do
        navegador, com o botao desligado enquanto roda)."""
        if origem == "abertura":
            threading.Thread(target=_abertura, daemon=True).start()
            return
        # O aviso de navegador ocupado vem ANTES de pegar a trava: ele abre
        # janela e pode abrir a aba da pessoa, e o que levantar ali com a
        # trava na mao a prenderia ate fechar o app - todo clique diria "ja
        # estao sendo atualizadas" e a abertura seguinte pularia.
        if aba_anx.avisar_se_ocupado("a atualização das contas", aba=None):
            return
        if not _rodada_de_contas.acquire(blocking=False):
            messagebox.showinfo("Contas",
                                "As contas já estão sendo atualizadas.")
            return
        # Da trava ate a entrega ao `submeter`, tudo dentro do `try`: o
        # `_fim_do_botao` do `except` solta a trava e religa o botao.
        try:
            b_atualizar_contas.configure(state="disabled")
            aba_anx.submeter("Atualizar contas", _t_atualizar, dona=None)
        except Exception as e:                            # noqa: BLE001
            _fim_do_botao(None, None, None, "", None, e)

    _atualizar_contas("abertura")

    root.after(1500, lambda: _mostrar_avisos_do_painel(root, _avisos_painel))
    root.mainloop()


if __name__ == "__main__":
    main()
