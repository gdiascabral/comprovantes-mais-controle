# -*- coding: utf-8 -*-
"""Confirmações antes de gravar e estado final verdadeiro (usabilidade, 23/12).

Sem janela nenhuma: cada método roda sobre um `self` falso e o `messagebox` é
trocado. Nada daqui fala com ERP, banco ou navegador.
"""
import queue
import threading
from decimal import Decimal
from types import SimpleNamespace

import pytest

from acessorias import frame as acs
from anexar import anexar_comprovantes as anx
from aportes import aportes_frame as apt
from baixar_comprovantes import comprovantes_frame as bxc
from baixar_comprovantes import inter_baixar, sicoob_baixar
from contratos import frame as ctr
from extratos_sicoob import extratos_frame as ext
from extratos_sicoob import sicoob_contas
from guias import painel as guias
from guias.modelos import ALTERAR, CRIAR
from nuvem import usuarios_frame as usr
import separar_renomear.separar_renomear as sep


class _Botao:
    def __init__(self, state="normal"):
        self.state, self.text = state, ""

    def config(self, **k):
        self.__dict__.update(k)

    configure = config


class _Var:
    def __init__(self, v):
        self.v = v

    def get(self):
        return self.v


def _itens(q):
    saida = []
    while not q.empty():
        saida.append(q.get_nowait())
    return saida


def _responde(monkeypatch, modulo, nome, resposta):
    chamadas = []

    def f(titulo, texto, **k):
        chamadas.append((titulo, texto, k))
        return resposta

    monkeypatch.setattr(modulo.messagebox, nome, f)
    return chamadas


# ---- 1 e 3: aportes
def _aportes(monkeypatch, itens, criados=(), incertos=()):
    monkeypatch.setattr(apt, "expandir", lambda *a: [dict(i) for i in itens])
    return SimpleNamespace(
        operacoes=[SimpleNamespace(valor=Decimal("100"), resumo=lambda: "op")],
        entidades={}, subcontas={}, obra_padrao="", criados=[set(criados)],
        incertos=[set(incertos)], assinaturas=[{}],
        _lista_travada=lambda: False, _resolver_incertos=lambda: None,
        _marcas_conferem=lambda *a: True)


def test_lancamento_incerto_nasce_em_cancelar(monkeypatch):
    f = _aportes(monkeypatch, [{"valor": 1, "tipo_lancamento": "pagamento"}], incertos={0})
    perguntas = _responde(monkeypatch, apt, "askyesnocancel", None)
    apt.AportesFrame._resolver_incertos(f)
    assert perguntas[0][2] == {"default": "cancel", "icon": "warning"}


@pytest.mark.parametrize("criados, incertos, n, total", [
    ((), (), 2, "R$ 100,00"),              # as duas pontas não somam em dobro
    ((0,), (), 1, "R$ 100,00"),            # segunda tentativa: só o recebimento
    ((0,), (1,), 0, "R$ 0,00"),
])
def test_confirmacao_conta_so_o_que_vai_ser_criado(monkeypatch, criados, incertos, n, total):
    par = [{"tipo_lancamento": t, "valor": Decimal("100")}
           for t in ("pagamento", "recebimento")]
    f = _aportes(monkeypatch, par, criados, incertos)
    perguntas = _responde(monkeypatch, apt, "askyesno", False)
    apt.AportesFrame._lancar(f)
    assert f"Criar {n} lançamento(s)" in perguntas[0][1] and total in perguntas[0][1]
    assert perguntas[0][2] == {"default": "no"}


# ---- 2: guias
@pytest.mark.parametrize("resposta", [False, True])
def test_lancar_guias_pergunta_antes_de_gravar(monkeypatch, resposta):
    alvo = [SimpleNamespace(acao=a, guia=SimpleNamespace(valor=Decimal(v)))
            for a, v in ((CRIAR, "10.50"), (ALTERAR, "20"))]
    submetidos = []
    f = SimpleNamespace(
        marcadas=lambda: alvo, ocupado=lambda: None, aba=None, periodo=(2026, 12),
        anx=SimpleNamespace(avisar_se_ocupado=lambda *a, **k: False,
                            submeter=lambda *a, **k: submetidos.append(a)),
        _t_lancar=None, _tarefa="")
    perguntas = _responde(monkeypatch, guias, "askyesno", resposta)
    guias.GuiasPainel.lancar(f)
    texto = perguntas[0][1]
    assert "1 título(s) a criar e 1 a alterar" in texto and "R$ 30,50" in texto
    assert perguntas[0][2]["default"] == "no"
    assert len(submetidos) == int(resposta)


# ---- 4: acessórias
def test_envio_ao_escritorio_nasce_em_nao(monkeypatch):
    envio = SimpleNamespace(pronta=True, tamanho=1, empresa="EMPRESA UM",
                            caminho=SimpleNamespace(name="a.zip"))
    f = SimpleNamespace(worker=None, _guardar_edicao=lambda: None, envios=[envio],
                        _log=lambda *a: None)
    monkeypatch.setattr(acs.pacote, "impedimentos", lambda e: [])
    perguntas = _responde(monkeypatch, acs, "askyesno", False)
    acs.AcessoriasFrame.enviar(f)
    assert perguntas[0][2] == {"default": "no", "icon": "warning"}


# ---- 5, 6 e 9: anexar
def _anexar_tela(erros_nao_tentados=0, simulando=False):
    q = queue.Queue()
    botao = _Botao
    anotado, recados = [], []
    f = SimpleNamespace(
        q=q, b2=botao(), b_pause=botao(), b_stop=botao(), b_rel=botao(), lbl=botao(),
        pb=SimpleNamespace(stop=lambda: None, config=lambda **k: None),
        barra_exec=SimpleNamespace(terminou=recados.append),
        _nao_tentados=erros_nao_tentados, _simulando=simulando,
        _anotar=lambda *a: anotado.append(a), after=lambda *a: None, _drain=None)
    f._mostrar_parada = lambda *a: anx.AnexarFrame._mostrar_parada(f, *a)
    return f, anotado, recados


@pytest.mark.parametrize("nao_tentados, erros, estado", [(0, 2, "atencao"), (2, 0, "ok")])
def test_erros_contam_no_fim_e_o_parado_nao_e_erro(monkeypatch, nao_tentados, erros, estado):
    f, anotado, recados = _anexar_tela(nao_tentados)
    avisos = _responde(monkeypatch, anx, "showinfo", None)
    f.q.put(("fim", (3, 5, 0, 0, "")))
    anx.AnexarFrame._drain(f)
    assert anotado[0][0] == estado and anotado[0][2]["erros"] == erros
    assert ("com erro" in recados[0]) == bool(erros)
    assert ("não confirmados" in avisos[0][1]) == bool(erros)


def test_simulacao_nao_vira_atividade(monkeypatch):
    f, anotado, recados = _anexar_tela(simulando=True)
    avisos = _responde(monkeypatch, anx, "showinfo", None)
    f.q.put(("fim", (5, 5, 0, 0, "")))
    anx.AnexarFrame._drain(f)
    assert anotado == []
    assert "SIMULAÇÃO: nada foi enviado" in recados[0]
    assert "SIMULAÇÃO: nada foi enviado" in avisos[0][1]


def test_parada_por_erro_sai_da_tela_de_processando(monkeypatch):
    f, anotado, _ = _anexar_tela()
    _responde(monkeypatch, anx, "showwarning", None)
    f.q.put(("parou", (4, "rel.xlsx")))
    anx.AnexarFrame._drain(f)
    assert f.lbl.text.startswith("Parou por erro, 4 já anexado(s)")
    assert f.ultimo_relatorio == "rel.xlsx" and anotado[0][0] == "erro"


def test_excecao_no_meio_grava_o_relatorio_parcial(monkeypatch, tmp_path):
    def cai(*a, **k):
        raise RuntimeError("navegador caiu")

    respostas = iter(["anexado", None])
    monkeypatch.setattr(anx, "anexar_um", lambda *a, **k: next(respostas) or cai())
    monkeypatch.setattr(anx.planilha, "carregar_tarefas", lambda *a, **k: [
        {"launchId": "1", "valor": "1", "arquivo": "a", "arquivo_bruto": "a"}] * 2)
    f = SimpleNamespace(q=queue.Queue(), _log=lambda *a: None, mc=None, api=None,
                        garantir_sessao=lambda: None, _checar_pausa=lambda: False)
    anx.AnexarFrame._t_lista(f, str(tmp_path), "lista.csv", False)
    assert [i for i in _itens(f.q) if i[0] == "parou"] == [("parou", (1, ""))]

    parcial = []
    f._relatorio = lambda *a: parcial.append(a) or "rel.xlsx"
    anx.AnexarFrame._parou_por_erro(f, [{"resultado": "anexado"}], [], [], "p")
    assert parcial and _itens(f.q) == [("parou", (1, "rel.xlsx"))]


# ---- 10: período novo
def test_mudar_o_periodo_descarta_os_pagos():
    f = SimpleNamespace(worker=None, pagos=[1], v_modo=_Var("auto"), b2=_Botao(),
                        lbl=_Botao())
    anx.AnexarFrame._datas_mudaram(f)
    assert f.pagos == [] and f.b2.state == "disabled"


def test_busca_nova_descarta_os_pagos_antes_de_ler(monkeypatch):
    f = SimpleNamespace(
        v_ini=_Var("01/12/2026"), v_fim=_Var("02/12/2026"), v_modo=_Var("auto"),
        v_pasta=_Var("."), pagos=[1], b1=_Botao(), b2=_Botao(), lbl=_Botao(),
        log=SimpleNamespace(delete=lambda *a: None),
        pb=SimpleNamespace(config=lambda **k: None, start=lambda *a: None),
        submeter=lambda *a: None, _t_conectar=None)
    anx.AnexarFrame.conectar(f)
    assert f.pagos == [] and f.b2.state == "disabled"


# ---- 7 e 11: baixar comprovantes
def _fila(monkeypatch, tmp_path, inter_falha=False):
    linhas = {
        "Sicoob:1": {"banco": "Sicoob", "conta": "1", "marcada": True, "empresa": "A"},
        "Inter:B": {"banco": "Inter", "conta": "B", "marcada": True, "empresa": "B"},
    }

    def sicoob_cai(*a, **k):
        raise RuntimeError("Chrome não abriu")

    def inter_ok(conta, *a, **k):
        if inter_falha:
            raise RuntimeError("caiu")
        return inter_baixar.Resultado(conta=conta)

    monkeypatch.setattr(sicoob_baixar, "baixar_em_varios_logins", sicoob_cai)
    monkeypatch.setattr(inter_baixar, "baixar", inter_ok)
    monkeypatch.setattr(sicoob_contas, "carregar", lambda: SimpleNamespace(empresas=[]))
    f = SimpleNamespace(q=queue.Queue(), linhas=linhas, _parar=threading.Event())
    for nome in ("_marcar_parados", "_marcar_erro", "_fazer_inter"):
        metodo = getattr(bxc.ComprovantesFrame, nome)
        setattr(f, nome, metodo.__get__(f))
    bxc.ComprovantesFrame._trabalhar(f, "01/12/2026", "02/12/2026", tmp_path / "d")
    return _itens(f.q)


@pytest.mark.parametrize("inter_falha, erros", [(False, 1), (True, 2)])
def test_falha_do_sicoob_nao_impede_o_inter(monkeypatch, tmp_path, inter_falha, erros):
    itens = _fila(monkeypatch, tmp_path, inter_falha)
    estados = {v[0]: v[1] for t, v in itens if t == "situacao"}
    assert estados["Sicoob:1"] == "erro"
    assert estados["Inter:B"] == ("erro" if inter_falha else "vazio")
    assert itens[-1] == ("fim", erros)


def test_fim_com_erro_nao_diz_pronto():
    f = SimpleNamespace(q=queue.Queue(), b_ir=_Botao(), b_parar=_Botao(), lbl=_Botao(),
                        _parar=threading.Event(), _log=lambda *a: None,
                        after=lambda *a: None, _drenar=None)
    f.q.put(("fim", 2))
    bxc.ComprovantesFrame._drenar(f)
    assert f.lbl.text.startswith("Parou por erro em 2 conta(s)")


def test_baixar_comprovantes_diz_que_esta_ocupado_e_para_ao_fechar():
    f = SimpleNamespace(worker=SimpleNamespace(done=lambda: False), _parar=threading.Event())
    assert bxc.ComprovantesFrame.ocupado(f) == "Baixar comprovantes"
    f.worker = None
    assert bxc.ComprovantesFrame.ocupado(f) is None
    bxc.ComprovantesFrame.fechar(f)
    assert f._parar.is_set()


# ---- 8: estado real no Início
def _atividade(monkeypatch, classe, modulo, fila):
    anotado = []
    monkeypatch.setattr(modulo.widgets, "registrar_atividade",
                        lambda *a, **k: anotado.append(a))
    f = SimpleNamespace(q=queue.Queue(), after=lambda *a: None, _drain=None)
    f.q.put(fila)
    classe._drain(f)
    return anotado


def test_o_inicio_recebe_o_estado_que_a_rotina_mandou(monkeypatch):
    assert _atividade(monkeypatch, ext.ExtratosSicoobFrame,
                      ext,
                      ("atividade", ("erro", "x")))[0][2] == "erro"
    assert _atividade(monkeypatch, ctr.ContratosFrame, ctr,
                      ("atividade", ("atencao", "x")))[0][2] == "atencao"


def test_download_dos_extratos_que_cai_vira_erro():
    def cai():
        raise RuntimeError("banco fora")

    f = SimpleNamespace(q=queue.Queue(), _log=lambda *a: None, _garantir_mapa=cai)
    classe = next(v for v in vars(ext).values()
                  if isinstance(v, type) and "_t_baixar" in vars(v))
    classe._t_baixar(f)
    assert [v[0] for k, v in _itens(f.q) if k == "atividade"] == ["erro"]


def test_separar_anota_o_erro(monkeypatch):
    anotado = []
    monkeypatch.setattr(sep.widgets, "registrar_atividade", lambda *a, **k: anotado.append(a))
    f = SimpleNamespace(fila=queue.Queue(), btn=_Botao(), _resumo="", after=lambda *a: None,
                        barra_exec=SimpleNamespace(terminou=lambda *_: None), _drain=None)
    f.fila.put(("fim", ("erro", "parou por erro: x")))
    sep.SepararFrame._drain(f)
    assert anotado[0][2:] == ("erro", "parou por erro: x")


# ---- 12: desativar usuário
@pytest.mark.parametrize("resposta", [False, True])
def test_desativar_confirma_pelo_nome(monkeypatch, resposta):
    feitos = []
    u = SimpleNamespace(como_chamar="Pessoa Exemplo", situacao="ativo", user_id="1")
    f = SimpleNamespace(_selecionado=lambda: u, _lista=[],
                        _trabalhar=lambda *a: feitos.append(a))
    monkeypatch.setattr(usr.usuarios, "sobraria_admin", lambda *a, **k: True)
    perguntas = _responde(monkeypatch, usr, "askyesno", resposta)
    usr.UsuariosFrame._desativar(f)
    assert "Pessoa Exemplo" in perguntas[0][1] and perguntas[0][2]["default"] == "no"
    assert len(feitos) == int(resposta)
