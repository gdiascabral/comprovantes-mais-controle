# -*- coding: utf-8 -*-
"""Comprovantes de pagamento do Sicoob, por API, para várias contas num login.

**A diferença que manda no desenho:** no Inter cada conta é um login — 18
contas seriam 18 QR. Aqui um login enxerga as 18, e é por isso que o Sicoob vem
primeiro na fila da aba: um acesso resolve o que no Inter custaria dezoito.

O que a tela faz, e que aqui se faz direto (endereços de 25/09/2026):

    GET  /api/comprovantes/pagamentos?isNovaEmissao=true&tipoPagamento=
         &dataInicio=&dataFim=
         devolve a lista, com data, valor, situação e o código de barras
    POST /api/comprovantes/pagamentos   [os itens]
         devolve o comprovante em HTML — um por item

Até 24/09/2026 eram `consultar` e `detalhar`. O Sicoob troca esses endereços
sem aviso, e por isso eles não são constantes: ver `Rotas` e o bloco "os
endereços que a tela usa" — o robô tenta os conhecidos e, sem nenhum, aprende
o novo pela própria tela e o guarda para a rodada seguinte.

**O PDF não existe do lado do banco.** O documento vem em HTML, e a tela o
imprime. Isso cai na armadilha que o `extratos_sicoob/sicoob_client.py` já
documenta e já resolveu: o botão de imprimir chama `window.print()`, que abre o
diálogo modal do Windows e trava o lote inteiro. A saída, copiada de lá, é
gerar o arquivo por `Page.printToPDF` do CDP — `page.pdf()` do Playwright
recusa navegador com janela.

**A sessão expira em 20 minutos**, e são 18 contas. Por isso cada conta é um
`Resultado` próprio e a falha de uma não derruba as outras: quem chama percorre
a fila e reentra se precisar, como o `sicoob_baixar.baixar_mes` dos extratos já
faz.

**A tela de Comprovantes não tem Pix.** É outra tela do Sicoob
(`#/pix/extrato-pix`), com API própria (`/api/pix/lancamentos`) — confirmado
lendo a Rede do navegador em 10/09/2026 (não achado antes por dedução: o
Sicoob não documenta nada disso). Ela devolve, para o Pix, o que o Comprovantes
devolve para o resto: uma lista e um detalhe por item — só que o detalhe vem
em **JSON estruturado**, não em HTML pronto (`detalhar_pix`), porque nem a
PRÓPRIA tela do Sicoob tem um comprovante de Pix pré-montado: ela monta a
modal "Comprovante Pix" no navegador a partir desses mesmos campos, e o botão
de imprimir dela é o mesmo `window.print()` de sempre — confirmado clicando
"Exportar" (baixa Excel, não PDF) e "Emitir comprovantes" (abre a mesma tela
de impressão). `html_do_comprovante_pix` reconstrói esse layout à mão, o que
é mais simples que o caminho do Comprovantes comum: não precisa abrir a modal
na tela nem lidar com o CSS do banco.

**A lista de Pix é pedida pela PRÓPRIA tela, não por URL montada à mão.**
`numCooperativa`, `numCpfCnpj`, `ispbCooperativa` e o fuso exato de
`dataInicial`/`dataFinal` só existem dentro da sessão da conta aberta —
chutar um deles arrisca pedir o Pix de OUTRA conta sem nada denunciar, a
mesma razão pela qual `ir_para_comprovantes` não usa `goto`. `listar_pix`
preenche o filtro de período de verdade e lê a resposta que a tela recebeu.

**Os seletores do formulário saem do HTML de verdade, não de rótulo.** A
primeira versão (v2.0.188) procurava "Inicial"/"Final" por `get_by_label` e
`text=`, e travou 45s em todas as contas na primeira rodada real: aqueles
textos são `placeholder`, sem `<label>` nenhum, e `text=` só enxerga texto
renderizado. Em 11/09/2026 o `outerHTML` dos campos foi copiado do console do
navegador, e hoje o formulário é tocado pelos atributos fixos que ele tem:
`input[name=selecao][value="2"]` (rádio "Período"), `input[name=dataInicial]`,
`input[name=dataFinal]` e `button[data-content-label=Consultar]`. O que ainda
falta é uma rodada ao vivo inteira — lista, detalhe e PDF — com esses
seletores."""
from __future__ import annotations

import base64
import html
import json
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import util

#: O diagnóstico do módulo. As funções que baixam recebem um `log` PRÓPRIO —
#: o recado que aparece no Registro da aba — e o parâmetro SOMBREIA este nome
#: lá dentro; este aqui é para o que falha longe do Registro.
log = util.log(__name__)

from . import ja_baixados, nome_final

BASE = "https://ib.sicoob.com.br/sicoobnet"
URL_COMPROVANTES = f"{BASE}/ib/#/comprovantes"

#: Os tipos que a tela oferece, com o código que a API usa. `TODOS` é o que
#: interessa por ora — separar por tipo seria uma consulta por tipo, e a lista
#: já vem completa numa só.
TIPO_TODOS = "TODOS"

#: Quanto se espera o HTML de cada comprovante virar PDF. Generoso: é trabalho
#: local, mas a fonte e o logo do SISBR carregam antes de imprimir.
ESPERA_RENDER = 800


class SicoobFalhou(RuntimeError):
    """O que impediu esta conta de terminar. Não derruba a fila."""


@dataclass
class Resultado:
    """O que aconteceu com UMA conta."""

    conta: str = ""
    baixados: list[Path] = field(default_factory=list)
    falhas: list[str] = field(default_factory=list)
    no_periodo: int = 0
    pix_no_periodo: int = 0               # Pix é tela e API separadas
    motivo: str = ""                     # "" = deu certo

    @property
    def ok(self) -> bool:
        return not self.motivo

    def resumo(self) -> str:
        if self.motivo:
            return self.motivo
        total = self.no_periodo + self.pix_no_periodo
        if not total:
            return "sem comprovantes no período"
        falhou = f" · {len(self.falhas)} falharam" if self.falhas else ""
        pix = f" (+{self.pix_no_periodo} de Pix)" if self.pix_no_periodo else ""
        return f"{len(self.baixados)} de {total} comprovantes{pix}{falhou}"


# --------------------------------------------------------------- sem tela

def data_do_lancamento(texto: str) -> "datetime | None":
    """`"2026-08-24 00:00:00.0"` -> data. None quando não dá para ler.

    O Sicoob devolve a data em formato de banco de dados, e não no `dd/mm/aaaa`
    da tela — quem for comparar com o período precisa passar por aqui."""
    achado = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})", texto or "")
    if not achado:
        return None
    try:
        return datetime(*(int(p) for p in achado.groups()))
    except ValueError:
        return None


def dentro_do_periodo(item: dict, inicio: str, fim: str) -> bool:
    """O lançamento cai no período pedido? Sem data legível, fica de FORA.

    A API aceita `dataInicio`/`dataFim`, então isto é cinto e suspensório —
    existe porque no Inter um filtro de tela falhou CALADO e baixou três meses
    no lugar de uma semana. Conferir o que voltou custa nada."""
    quando = data_do_lancamento(item.get("dataLancamento") or "")
    try:
        d1 = datetime.strptime(inicio, "%d/%m/%Y")
        d2 = datetime.strptime(fim, "%d/%m/%Y")
    except (ValueError, TypeError):
        return False
    return bool(quando and d1 <= quando <= d2)


def _sem_acento(texto: str) -> str:
    """`TÍTULO` -> `TITULO`.

    Tirar o acento, e não substituí-lo: trocar por traço produzia `T-TULO`, que
    não se lê nem se procura. Nome de arquivo com acento também viaja mal entre
    máquinas e entre o Windows e o que vier depois."""
    cru = unicodedata.normalize("NFKD", texto or "")
    return re.sub(r"[^A-Za-z0-9]+", "-",
                  "".join(c for c in cru if not unicodedata.combining(c))
                  ).strip("-")


def nome_do_comprovante(item: dict, conta: str = "") -> str:
    """`SICOOB_2026-08-24_7190-20_TITULO_15057364.pdf`.

    Data, valor, o que é e o número do agendamento — que é o identificador do
    Sicoob, como o endToEnd é o do Pix. Sem carimbo de hora: ele diz quando o
    arquivo foi baixado, que não interessa a ninguém depois."""
    quando = data_do_lancamento(item.get("dataLancamento") or "")
    dia = quando.strftime("%Y-%m-%d") if quando else "0000-00-00"
    try:
        valor = f"{float(item.get('valorLancamento') or 0):.2f}".replace(".", "-")
    except (TypeError, ValueError):
        valor = "0-00"
    tipo = _sem_acento(item.get("tipoAgendamento") or "COMPROVANTE")[:24]
    limpar = lambda t: re.sub(r"[^A-Za-z0-9]+", "-", t or "").strip("-")  # noqa: E731
    ident = limpar(str(item.get("idAgendamento") or ""))[:20]
    return f"SICOOB_{dia}_{valor}_{tipo}_{ident}.pdf".replace("__", "_")


#: O que o Sicoob escreve quando a conta não tem comprovante no período. Ele
#: responde 400, e não uma lista vazia — o que é escolha dele, não erro nosso.
#: Estas são as marcas conhecidas; qualquer 400 com outro texto continua sendo
#: falha, e a mensagem mostra o que veio.
DIZERES_DE_VAZIO = ("nenhum registro", "nao foram encontrados",
                    "não foram encontrados", "nenhum comprovante",
                    "sem registros", "não encontrado", "nao encontrado",
                    # o endereço novo (25/09/2026): "Não existem comprovantes
                    # para essa conta corrente no período informado"
                    "não existem comprovantes", "nao existem comprovantes")


def e_conta_sem_movimento(resposta: dict) -> bool:
    """Este 400 quer dizer "não há nada aqui"?

    Distinguir importa: conta parada é normal e vira "sem lançamentos"; sessão
    caída é falha e precisa aparecer em vermelho. Tratar as duas igual esconde
    uma ou assusta com a outra."""
    if int(resposta.get("status") or 0) != 400:
        return False
    dito = (resposta.get("corpo") or "").lower()
    return any(marca in dito for marca in DIZERES_DE_VAZIO)


def sem_pix(itens) -> list:
    """Tira os Pix da lista de Comprovantes.

    Regra do dono: Pix sai SÓ da tela de Extrato Pix; os demais, da Emissão
    de comprovantes. Desde 25/09/2026 a lista da Emissão também traz os Pix
    ("Pix via chave", "Pix copia e cola", com `tipoOperacaoPix`), e baixá-los
    aqui daria dois arquivos para cada Pix."""
    return [i for i in itens
            if not i.get("tipoOperacaoPix")
            and not (i.get("tipoAgendamento") or "").strip().lower()
            .startswith("pix")]


def so_efetivados(itens) -> list:
    """Só o que saiu da conta.

    Agendado ainda não é pagamento, e comprovante de agendamento na pasta do
    mês é o que faz alguém dar por pago o que ainda vai acontecer."""
    return [i for i in itens
            if (i.get("situacao") or "").strip().upper() == "EFETIVADO"]


# --------------------------------------------------------------- com tela

_JS_API = """
async ([url, metodo, corpo]) => {
    const opcoes = {method: metodo, credentials: 'include'};
    if (corpo) {
        opcoes.headers = {'Content-Type': 'application/json'};
        opcoes.body = JSON.stringify(corpo);
    }
    const r = await fetch(url, opcoes);
    if (!r.ok) {
        // O CORPO junto do status: "HTTP 400" sozinho nao diz se a conta nao
        // tem movimento, se o periodo e invalido ou se a sessao caiu -- e as
        // tres pedem coisas diferentes de quem le.
        let dito = '';
        try { dito = (await r.text()).slice(0, 300); } catch (e) { dito = ''; }
        return {status: r.status, erro: `HTTP ${r.status}`, corpo: dito};
    }
    try {
        return {dado: await r.json()};
    } catch (e) {
        return {erro: 'a resposta não é JSON'};
    }
}
"""



JS_IR_PARA = """
([rota]) => { location.hash = rota; return location.href; }
"""


def conta_aberta(page) -> str:
    """Qual conta a TELA diz estar aberta. "" quando não dá para ler.

    Existe porque a pergunta "troquei mesmo?" não tinha resposta: o
    `acessar_conta` devolve True por ter clicado, não por ter chegado.

    Quem LÊ o texto é `sicoob_client.conta_do_cabecalho`, que conhece as duas
    telas do Sicoob. A leitura que morava aqui só achava `CONTA 50.019-4`, e
    na tela "Novo" o cabeçalho é `3299 | 50.019-4 | PJ`."""
    from extratos_sicoob.sicoob_client import (JS_TEXTOS_DA_CONTA,
                                               conta_do_cabecalho)

    try:
        textos = page.evaluate(JS_TEXTOS_DA_CONTA) or {}
        return conta_do_cabecalho(textos.get("novo"), textos.get("corpo", ""))
    except Exception:                                        # noqa: BLE001
        # "" faz `mesma_conta` dizer não, e a troca de conta é recusada como
        # se a tela mostrasse outra — quando o que houve foi não conseguir
        # perguntar. Sem o número da conta na mensagem.
        log.warning("perguntando à tela do Sicoob qual conta está aberta",
                    exc_info=True)
        return ""


def mesma_conta(pedida: str, na_tela: str) -> bool:
    """`50.019-4` e `123450` são a mesma conta; só os dígitos importam."""
    so = lambda t: re.sub(r"\D", "", t or "")                # noqa: E731
    return bool(so(pedida)) and so(pedida) == so(na_tela)


def ir_para_comprovantes(page) -> None:
    """Vai à tela de comprovantes SEM recarregar a aplicação.

    `page.goto` numa URL com `#` recarrega a SPA inteira, e ela reinicia na
    conta PADRÃO — jogando fora a troca que acabou de ser feita. Foi assim que
    uma rodada com 13 contas trouxe o comprovante de outra conta em três
    delas e HTTP 400 em seis: eu trocava e em seguida desfazia a troca.

    Mexer só no `location.hash` dispara a rota do Angular sem recarregar, e a
    conta escolhida continua valendo.
    """
    page.evaluate(JS_IR_PARA, ["#/comprovantes"])
    page.wait_for_timeout(3000)

# ------------------------------------------- os endereços que a tela usa
# O Sicoob troca os endereços da tela de Comprovantes sem aviso. Em 25/09/2026
# a lista saiu de `consultar` para `pagamentos?isNovaEmissao=true` e o
# documento de `POST detalhar` para `POST pagamentos`; os antigos passaram a
# responder 500 e a rodada inteira parou — nem o Pix, que não tinha mudado,
# chegou a ser tentado. Nenhum código trazia o endereço novo.
#
# Por isso o endereço não é uma constante só: é uma FILA de tentativa. Primeiro
# o que a última rodada aprendeu, depois os conhecidos. Se nenhum responde, o
# robô faz o que a pessoa faria — clica Consultar (e Emitir) na própria tela —,
# lê qual endereço a tela chamou, e guarda para as próximas rodadas
# (`sicoob_rotas.json`, ao lado do app). A troca seguinte do banco se corrige
# sozinha enquanto os botões da tela continuarem sendo Consultar e Emitir.

#: A lista, do mais novo ao mais velho. O período e o tipo são acrescentados.
ROTAS_LISTA = ("/api/comprovantes/pagamentos?isNovaEmissao=true",
               "/api/comprovantes/consultar")
#: O documento de UM item (POST com a lista de um item).
ROTAS_DOCUMENTO = ("/api/comprovantes/pagamentos",
                   "/api/comprovantes/detalhar")

#: Os parâmetros que o robô preenche; o resto da URL é o endereço.
_FILTROS_DA_LISTA = ("tipoPagamento", "dataInicio", "dataFim")

#: Paginação e filtro nunca são endereço: aprendê-los junto faria a próxima
#: conta cair numa página ou situação que não é a dela. Comparação sem caixa;
#: nomes que COMEÇAM com `tipo`/`situacao` também caem aqui (ex.: `tipoConta`).
_PARAMS_DESCARTADOS = {"page", "size", "limit", "offset", "pagina", "tamanho",
                       "situacao", "tipo"}

#: 5+ dígitos seguidos no caminho ou num valor é conta, CPF/CNPJ ou id — dado
#: da PESSOA, nunca do endereço. Aprender isso arrisca chamar outra conta com
#: a sessão de quem estiver logado depois.
_RE_DIGITOS_PERIGOSOS = re.compile(r"\d{5,}")

#: Status que querem dizer "este endereço não serve" — e não "o servidor
#: entendeu e recusou". 400 com texto fica de fora de propósito: é a resposta
#: de um endereço CERTO (período inválido, conta parada), e trocar de rota
#: por ele esconderia o motivo verdadeiro.
#:
#: **Limite conhecido (F9), decisão e não descuido**: para a busca da LISTA,
#: um 400 cujo texto não está em `DIZERES_DE_VAZIO` continua sendo tratado
#: como "endereço certo, motivo de verdade" — nunca como "este endereço não
#: serve". Se o banco um dia trocar o endereço VELHO da lista por um que
#: responda 400 (em vez de 404/500) com um texto novo, este código não se
#: corrige sozinho: ele aparece como falha carregando o texto do banco, não
#: como "a tela mudou". Quem revisar essa falha deve olhar aqui antes de
#: supor bug novo.
_ROTA_NAO_SERVE = (404, 405, 410, 500, 501, 502, 503)


def rota_da_url(url: str) -> str:
    """`https://ib.sicoob.com.br/sicoobnet/api/x?a=1&dataInicio=..` ->
    `/api/x?a=1`. "" quando a URL não é da API do internet banking, ou
    quando o caminho ou algum parâmetro que sobrar carrega 5+ dígitos
    seguidos — conta, CPF/CNPJ ou id não são endereço (F2).

    Só se aprende endereço do próprio Sicoob e dentro de `/api/`: o que for
    parar no arquivo de rotas é chamado com a sessão do banco."""
    from urllib.parse import parse_qsl, urlencode, urlsplit

    partes = urlsplit(url or "")
    if partes.scheme != "https" or partes.netloc != "ib.sicoob.com.br":
        return ""
    caminho = partes.path
    if caminho.startswith("/sicoobnet"):
        caminho = caminho[len("/sicoobnet"):]
    if not caminho.startswith("/api/"):
        return ""
    if _RE_DIGITOS_PERIGOSOS.search(caminho):
        return ""
    resto = []
    for k, v in parse_qsl(partes.query, keep_blank_values=True):
        if k in _FILTROS_DA_LISTA:
            continue
        kl = k.lower()
        if kl in _PARAMS_DESCARTADOS or kl.startswith("tipo") \
                or kl.startswith("situacao"):
            continue
        if _RE_DIGITOS_PERIGOSOS.search(v):
            return ""
        resto.append((k, v))
    return caminho + (f"?{urlencode(resto, safe='/')}" if resto else "")


class Rotas:
    """Os endereços a tentar, com o aprendido na frente. Nunca levanta.

    O arquivo é só memória entre rodadas: ilegível, ou com algo que não é
    endereço do Sicoob, vale como se não existisse — as conhecidas continuam
    na fila. `caminho=None` não grava nada."""

    CONHECIDAS = {"lista": "ROTAS_LISTA", "documento": "ROTAS_DOCUMENTO"}

    def __init__(self, caminho=None):
        self.caminho = Path(caminho) if caminho else None
        self._aprendidas = self._ler()

    def _ler(self) -> dict:
        if not self.caminho:
            return {}
        try:
            dados = json.loads(self.caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(dados, dict):
            return {}
        return {tipo: rota for tipo, rota in dados.items()
                if tipo in self.CONHECIDAS and isinstance(rota, str)
                and rota.startswith("/api/")}

    def candidatas(self, tipo: str) -> list:
        conhecidas = list(globals()[self.CONHECIDAS[tipo]])
        primeira = self._aprendidas.get(tipo)
        fila = ([primeira] if primeira else []) + conhecidas
        return list(dict.fromkeys(fila))

    def aprender(self, tipo: str, rota: str) -> None:
        if not rota.startswith("/api/") or self._aprendidas.get(tipo) == rota:
            return
        self._aprendidas[tipo] = rota
        if not self.caminho:
            return
        try:
            self.caminho.write_text(json.dumps(self._aprendidas, indent=1),
                                    encoding="utf-8")
        except OSError:
            log.warning("guardando o endereço aprendido do Sicoob",
                        exc_info=True)


_ROTAS_DA_RODADA = None


def rotas_do_app() -> Rotas:
    """As rotas guardadas ao lado do app, uma instância por processo."""
    global _ROTAS_DA_RODADA
    if _ROTAS_DA_RODADA is None:
        _ROTAS_DA_RODADA = Rotas(Path(util.pasta_base()) / "sicoob_rotas.json")
    return _ROTAS_DA_RODADA


def _nao_serve(resposta: dict) -> bool:
    return bool(resposta.get("erro")) and \
        int(resposta.get("status") or 0) in _ROTA_NAO_SERVE


def _escutar(page, acao, reconhecer, tempo: float = 12.0) -> str:
    """Faz `acao()` na tela e devolve a URL da primeira resposta que
    `reconhecer` aceitar. "" quando nada aparece no tempo.

    As respostas são guardadas pelo ouvinte e examinadas FORA dele: ler o
    corpo dentro do callback do Playwright síncrono trava o despacho.

    **O ouvinte tem de ser uma função Python, nunca um método embutido.** O
    Playwright sync faz `setattr(handler, "_pw_impl_instance_", ...)` no que
    recebe — `vistas.append` é `list.append`, um `builtin_function_or_method`
    que recusa `setattr` com `AttributeError`, e a descoberta de rota sempre
    devolvia "" (provado ao vivo em 25/09/2026). `guardar` é uma função
    interna comum, que aceita o atributo, e é o MESMO objeto passado ao `on`
    que precisa ir para o `remove_listener` — não outro `lambda`."""
    vistas = []

    def guardar(resposta):
        vistas.append(resposta)

    page.on("response", guardar)
    try:
        acao()
        examinadas = 0
        for _ in range(int(tempo * 4)):
            while examinadas < len(vistas):
                resposta = vistas[examinadas]
                examinadas += 1
                try:
                    if reconhecer(resposta):
                        return resposta.url
                except Exception:                            # noqa: BLE001
                    continue
            page.wait_for_timeout(250)
        return ""
    finally:
        try:
            page.remove_listener("response", guardar)
        except Exception:                                    # noqa: BLE001
            pass


def _clicar_consultar(page) -> None:
    botao = page.locator('button[data-content-label="Consultar"]')
    if not botao.count():
        botao = page.get_by_role("button",
                                 name=re.compile(r"^\s*Consultar\s*$", re.I))
    botao.first.click(timeout=5000)


def _e_resposta_da_lista(resposta) -> bool:
    """`all([])` é True — uma lista vazia não pode servir de prova de que o
    endereço é o certo (F3): exige pelo menos um item reconhecível.

    O 400 de "conta parada" só vale como prova quando o CAMINHO fala de
    comprovante: um 400 de outro endpoint que por acaso caia no `dataInicio=`
    não é a mesma coisa (F3)."""
    pedido = resposta.request
    if pedido.method != "GET" or "/api/" not in resposta.url \
            or "dataInicio=" not in resposta.url:
        return False
    if resposta.status == 400:
        if "comprovante" not in resposta.url.lower():
            return False
        return e_conta_sem_movimento({"status": 400, "corpo": resposta.text()})
    dado = resposta.json()
    return isinstance(dado, list) and bool(dado) and all(
        isinstance(i, dict) and "idAgendamento" in i and "situacao" in i
        for i in dado[:3])


def _descobrir_rota_da_lista(page) -> str:
    """Clica Consultar na tela de Comprovantes e lê o endereço que ela usou.
    "" quando não dá — nunca levanta."""
    try:
        ir_para_comprovantes(page)
        return rota_da_url(_escutar(page, lambda: _clicar_consultar(page),
                                    _e_resposta_da_lista))
    except Exception:                                        # noqa: BLE001
        log.warning("aprendendo o endereço da lista de Comprovantes pela tela",
                    exc_info=True)
        return ""


def _e_resposta_do_documento(resposta) -> bool:
    if resposta.request.method != "POST" or "/api/" not in resposta.url \
            or resposta.status != 200:
        return False
    dado = resposta.json()
    return isinstance(dado, list) and bool(dado) \
        and isinstance(dado[0], dict) and "comprovante" in dado[0]


def _descobrir_rota_do_documento(page, item: dict) -> str:
    """Clica Emitir na linha do item e lê o endereço que a tela usou.

    Precisa da tabela montada, por isso consulta antes. O "Emitir" mora num
    menu que só abre no ⋮ da linha; o `click()` do DOM alcança o link mesmo
    fechado. Depois fecha a gaveta do comprovante com Esc.

    **Desliga `window.print` antes do clique** (F6): ao vivo o Emitir abriu
    só uma gaveta, sem imprimir, mas o diálogo de impressão do Chrome é
    modal e travaria o lote inteiro se algum dia disparasse — defesa
    barata, sem depender de nunca acontecer."""
    ident = str(item.get("idAgendamento") or "")
    try:
        ir_para_comprovantes(page)
        _clicar_consultar(page)
        linha = page.locator("tr").filter(has_text=ident).first
        linha.wait_for(timeout=10000)
        page.evaluate("() => { window.print = () => {}; }")
        emitir = linha.locator("#btnEmitir")
        if not emitir.count():
            emitir = linha.get_by_text(re.compile(r"^\s*Emitir\s*$", re.I))
        url = _escutar(page, lambda: emitir.first.evaluate("el => el.click()"),
                       _e_resposta_do_documento)
        page.keyboard.press("Escape")
        return rota_da_url(url)
    except Exception:                                        # noqa: BLE001
        log.warning("aprendendo o endereço do comprovante pela tela",
                    exc_info=True)
        return ""


def _url_da_lista(rota: str, tipo: str, inicio: str, fim: str) -> str:
    junta = "&" if "?" in rota else "?"
    return (f"{BASE}{rota}{junta}tipoPagamento={tipo}"
            f"&dataInicio={inicio}&dataFim={fim}")


def _itens_da_lista(dado) -> tuple[list, list]:
    """(comprovantes, erros) do que a consulta da lista respondeu.

    A lista já veio pura e, desde 21/12/2026, vem embrulhada em
    {"comprovantes": [...], "erros": [...]}. Formato que não se reconhece é
    FALHA, nunca "vazio": foi lendo o embrulho como vazio, sem dizer nada, que
    nenhum boleto era baixado em conta nenhuma. Erro sem item também não é
    conta parada."""
    if isinstance(dado, list):
        return dado, []
    if isinstance(dado, dict) and isinstance(dado.get("comprovantes"), list):
        erros = dado.get("erros") or []
        erros = erros if isinstance(erros, list) else [erros]
        if erros and not dado["comprovantes"]:
            raise SicoobFalhou("o Sicoob devolveu erro na lista de "
                               "comprovantes, sem item nenhum — tente de novo")
        return dado["comprovantes"], erros
    raise SicoobFalhou("a lista de comprovantes veio num formato que o app não "
                       "conhece — o Sicoob mudou; avise quem cuida do app")


def listar(page, inicio: str, fim: str, tipo: str = TIPO_TODOS,
           rotas: "Rotas | None" = None, avisar=print) -> list:
    """Os comprovantes da conta ABERTA no período.

    Devolve lista vazia quando a conta não tem nada — inclusive quando o
    servidor diz isso por um HTTP 400, que foi o que ele fez em 6 das 13
    contas na primeira rodada de verdade. Conta parada não é falha: virar
    pill vermelha faria alguém procurar defeito onde não há.

    Levanta quando o 400 traz OUTRA coisa, e aí a mensagem carrega o que o
    servidor escreveu — "HTTP 400" sozinho não separa "conta sem movimento" de
    "sessão caiu".

    O endereço sai de `rotas` (ver o bloco "os endereços que a tela usa"):
    um que não serve cede a vez ao seguinte, e sem nenhum a própria tela
    ensina o novo."""
    rotas = rotas or rotas_do_app()
    tentadas = []

    def pedir(rota):
        resposta = page.evaluate(_JS_API, [_url_da_lista(rota, tipo, inicio, fim),
                                           "GET", None])
        tentadas.append(f"{rota} ({resposta.get('status') or 'ok'})")
        return resposta

    def aceitar(rota, resposta):
        if e_conta_sem_movimento(resposta):
            rotas.aprender("lista", rota)
            return []
        if resposta.get("erro"):
            dito = (resposta.get("corpo") or "").strip()
            raise SicoobFalhou("a consulta falhou: " + resposta["erro"]
                               + (f" — {dito[:160]}" if dito else ""))
        dado = resposta.get("dado")
        itens, erros = _itens_da_lista(dado)
        rotas.aprender("lista", rota)
        if erros:
            avisar(f"    o Sicoob devolveu {len(erros)} erro(s) junto da lista "
                   "de comprovantes — pode faltar algum; confira no site")
        return itens

    ja_tentadas = rotas.candidatas("lista")
    for rota in ja_tentadas:
        resposta = pedir(rota)
        if not _nao_serve(resposta):
            return aceitar(rota, resposta)

    nova = _descobrir_rota_da_lista(page)
    if nova:
        resposta = pedir(nova)
        if not _nao_serve(resposta):
            return aceitar(nova, resposta)
        if nova in ja_tentadas:
            # A própria tela apontou um endereço que JÁ tinha sido tentado
            # nesta chamada e continuou sem servir (F8): não é a tela que
            # mudou, é instabilidade do endereço certo — dizer "mudou" aqui
            # mandaria procurar defeito onde não há.
            raise SicoobFalhou(
                "o Sicoob respondeu erro na consulta de comprovantes (a tela "
                "não mudou: o endereço é o mesmo) — tente de novo mais tarde "
                "— tentei " + "; ".join(tentadas))
    raise SicoobFalhou(
        "a tela de Comprovantes do Sicoob mudou e não consegui aprender o "
        "endereço novo sozinho — tentei " + "; ".join(tentadas))


def _conteudo(resposta: dict):
    """O comprovante de uma resposta boa: `str` (HTML) ou `bytes` (PDF).
    None quando a resposta não traz documento; "" quando o que veio não é
    documento nenhum — nunca vira PDF de lixo (F4).

    Ramo sem base64: só serve texto com `<` (HTML de verdade). Ramo com
    base64 (campo novo de 25/09/2026, ainda não visto em `true`): só
    decodifica quando o texto, sem espaços, começa com `JVBER` — o prefixo
    base64 de `%PDF` —, e só aceita o resultado se de fato começar com
    `%PDF`; qualquer outra coisa é "" antes de chegar perto do disco."""
    dado = resposta.get("dado") or []
    if not (isinstance(dado, list) and dado and isinstance(dado[0], dict)):
        return None
    bruto = dado[0].get("comprovante") or ""
    if not dado[0].get("comprovanteBase64"):
        return bruto if "<" in bruto else ""
    sem_espacos = re.sub(r"\s+", "", bruto)
    if not sem_espacos.startswith("JVBER"):
        return ""
    try:
        decodificado = base64.b64decode(sem_espacos)
    except ValueError:
        return ""
    return decodificado if decodificado.startswith(b"%PDF") else ""


def detalhar(page, itens: list, rotas: "Rotas | None" = None) -> list:
    """O comprovante de cada item: `(item, html)` ou `(item, bytes do PDF)`;
    `(item, "")` quando não veio. Uma chamada, um item — ver o porquê.

    O endpoint aceita uma LISTA, e é tentador mandar tudo de uma vez. Não vale:
    no Inter, o endpoint equivalente também aceitava, e pedindo dois devolveu
    UM — grudou os comprovantes num arquivo só. Aqui o casamento entre item e
    HTML seria por posição, e um a menos faria cada arquivo levar o nome do
    pagamento errado. Ninguém veria até procurar um comprovante e achar outro.

    O endereço vem de `rotas`, como na `listar`; o que funcionar para o
    primeiro item vale para os seguintes, e a tela só é usada para aprender
    uma vez por rodada."""
    rotas = rotas or rotas_do_app()
    aprendeu_pela_tela = False
    saida = []
    for item in itens:
        conteudo = None
        for rota in rotas.candidatas("documento"):
            resposta = page.evaluate(_JS_API, [f"{BASE}{rota}", "POST", [item]])
            if resposta.get("erro"):
                # Erro em QUALQUER status (400 incluso) não é prova de nada
                # — só o conteúdo é. Aprender a rota que respondeu erro foi o
                # defeito de F5: a próxima conta herdaria o endereço ruim.
                continue
            candidato = _conteudo(resposta)
            if not candidato:
                continue
            conteudo = candidato
            rotas.aprender("documento", rota)
            break
        if conteudo is None and not aprendeu_pela_tela:
            aprendeu_pela_tela = True
            nova = _descobrir_rota_do_documento(page, item)
            if nova:
                resposta = page.evaluate(_JS_API, [f"{BASE}{nova}", "POST", [item]])
                if not resposta.get("erro"):
                    candidato = _conteudo(resposta)
                    if candidato:
                        conteudo = candidato
                        rotas.aprender("documento", nova)
        saida.append((item, conteudo or ""))
    return saida


#: De onde o HTML do comprovante foi tirado. `_com_base_href` ancora nele
#: qualquer caminho relativo (CSS, fonte, logo) que o HTML carregue — sem
#: isso o layout não resolve quando o arquivo é aberto de fora do site (ver
#: `_com_base_href`).
BASE_SICOOB = "https://ib.sicoob.com.br/sicoobnet/"


def _com_base_href(html: str, base: str = BASE_SICOOB) -> str:
    """Insere `<base href="...">` no HTML antes de imprimir.

    **Por que isto existe.** Um comprovante já baixado (Transferência entre
    Contas, 06/08/2026) sai com a data, o título e a hora um em cima do
    outro, e o resto da folha vazio — o layout que separaria essas três
    coisas em colunas não chega a carregar. O `detalhar` devolve um
    fragmento de página do Sicoob, cujo CSS é referenciado por caminho
    RELATIVO (`/sicoobnet/...`); `html_para_pdf` grava esse HTML num arquivo
    solto e abre por `file://`, onde um caminho relativo não aponta para
    lugar nenhum — o texto chega, o estilo que o organiza não. Um `<base
    href>` resolve isso sem tocar no HTML do banco: todo caminho relativo
    passa a resolver contra o site de origem, mesmo a página sendo aberta de
    um arquivo local.

    Pura de propósito — sem navegador — para o efeito valer prova por teste,
    e não só pela leitura de um PDF."""
    tag = f'<base href="{base}">'
    com_head = re.sub(r"(<head[^>]*>)", r"\1" + tag, html, count=1,
                      flags=re.IGNORECASE)
    if com_head != html:
        return com_head
    com_html = re.sub(r"(<html[^>]*>)", r"\1<head>" + tag + "</head>", html,
                      count=1, flags=re.IGNORECASE)
    if com_html != html:
        return com_html
    return tag + html


def html_para_pdf(ctx, html: str, destino: Path) -> Path:
    """Vira PDF sem passar pelo diálogo de impressão.

    O Sicoob não entrega PDF: entrega HTML, e a tela o manda para
    `window.print()`, que abre o preview modal do Chrome — trava o navegador,
    não fecha nem por CDP, e um clique distraído manda folha para a impressora.
    A saída é a mesma do `extratos_sicoob/sicoob_client.py`: abrir o HTML numa
    aba e imprimir por `Page.printToPDF`. (`page.pdf()` do Playwright recusa
    navegador com janela, e este roda com janela por causa do login manual.)

    Antes de gravar, `_com_base_href` ancora o HTML no site do Sicoob — sem
    isso o CSS do comprovante não carrega (ver o docstring dela)."""
    if not html.strip():
        raise SicoobFalhou("o comprovante veio vazio")
    with tempfile.TemporaryDirectory(prefix="sicoob_comp_") as tmp:
        arquivo = Path(tmp) / "comprovante.html"
        arquivo.write_text(_com_base_href(html), encoding="utf-8")
        aba = ctx.new_page()
        try:
            aba.goto(arquivo.as_uri(), wait_until="load")
            aba.wait_for_timeout(ESPERA_RENDER)
            sessao = ctx.new_cdp_session(aba)
            resposta = sessao.send("Page.printToPDF", {
                "printBackground": True,
                "marginTop": 0.4, "marginBottom": 0.4,
                "marginLeft": 0.4, "marginRight": 0.4,
            })
        finally:
            aba.close()
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(base64.b64decode(resposta["data"]))
    return destino


def gravar_comprovante(ctx, conteudo, destino: Path) -> Path:
    """Grava o que `detalhar` trouxe: PDF pronto vai direto para o disco;
    HTML passa pela impressão de `html_para_pdf`, como sempre."""
    if isinstance(conteudo, bytes):
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(conteudo)
        return destino
    return html_para_pdf(ctx, conteudo, destino)


def nome_livre(pasta: Path, nome: str) -> Path:
    """Um caminho que ainda não existe, numerando o repetido a partir do
    nome ORIGINAL — empilhar sufixo faz o terceiro sair `_1_2`."""
    base = Path(nome)
    destino = pasta / nome
    n = 1
    while destino.exists():
        destino = pasta / f"{base.stem}_{n}{base.suffix}"
        n += 1
    return destino


# --------------------------------------------------------------------- Pix
# A tela de Comprovantes não tem Pix -- é outra tela (#/pix/extrato-pix), com
# API própria. Ver o docstring do módulo para o que já foi confirmado lendo a
# Rede do navegador, e o que ainda depende de uma primeira rodada real.

_MEIO_INICIACAO_PIX = {"CHAVE": "Pix via chave", "QR_CODE": "Pix via QR Code",
                       "MANUAL": "Pix manual"}


def ir_para_pix(page) -> None:
    """Vai à tela de Pix sem recarregar a SPA — mesmo cuidado do
    `ir_para_comprovantes`: `page.goto` com `#` reinicia a aplicação na
    conta PADRÃO, jogando fora a troca de conta que acabou de ser feita."""
    page.evaluate(JS_IR_PARA, ["#/pix/extrato-pix"])
    page.wait_for_timeout(2500)


SEL_PERIODO_PIX = 'input[name="selecao"][value="2"]'
SEL_DATA_INICIAL_LIBERADA = 'input[name="dataInicial"]:not([disabled])'

# O rádio "Período" é um `p-radiobutton` do PrimeNG — HTML real, copiado do
# console em 11/09/2026:
#   <label><p-radiobutton id="radioConsultaIntervalo" name="selecao">
#     <div class="ui-radiobutton ui-widget">
#       <div class="ui-helper-hidden-accessible">
#         <input type="radio" name="selecao" value="2"></div>
#       <div role="radio" class="ui-radiobutton-box ...">...</div>
#   ...</p-radiobutton>&nbsp;Período:</label>
# O `input` fica escondido DE PROPÓSITO (`ui-helper-hidden-accessible`), e
# quem escuta o clique é a caixa ao lado. O `id` é o nome que o próprio Sicoob
# deu à opção; o `:has()` é a rede para o dia em que ele mudar. Nenhum dos dois
# alcança o "Selecione o mês" (`radioConsultaPeriodo`, `value="1"`).
SEL_CAIXA_PERIODO_PIX = (
    "p-radiobutton#radioConsultaIntervalo div.ui-radiobutton-box, "
    'p-radiobutton:has(input[name="selecao"][value="2"]) '
    "div.ui-radiobutton-box")
# O último recurso, sem caixa: o clique nativo no rótulo (ou no próprio input),
# que o navegador repassa ao rádio.
JS_CLICAR_RADIO = "el => (el.closest('label') || el).click()"

# O retrato do filtro que vai para o diagnostico.log quando "Período" não
# marca: é o HTML que faltava para acertar sem pedir print a ninguém. Sobe só
# até o menor pedaço que tem os dois rádios; 5+ dígitos seguidos (conta,
# cooperativa) saem mascarados.
JS_RETRATO_DO_FILTRO_PIX = r"""
() => {
    const radios = [...document.querySelectorAll('input[name="selecao"]')];
    const r2 = radios.find(o => o.value === '2');
    const r1 = radios.find(o => o.value === '1');
    const ini = document.querySelector('input[name="dataInicial"]');
    const estilo = (e) => {
        if (!e) return 'ausente';
        const s = getComputedStyle(e), b = e.getBoundingClientRect();
        return s.display + '/' + s.visibility + '/' + s.opacity + ' ' +
               Math.round(b.width) + 'x' + Math.round(b.height);
    };
    let grupo = r2, passos = 0;
    while (grupo && grupo.parentElement && passos < 8 &&
           !(r1 && grupo.contains(r1))) {
        grupo = grupo.parentElement;
        passos++;
    }
    return {
        rota: location.hash,
        radio2: estilo(r2),
        marcado: r2 ? r2.checked : null,
        dataInicial: ini ? (ini.disabled ? 'desabilitado' : 'habilitado')
                         : 'ausente',
        grupo: (grupo ? grupo.outerHTML : '')
            .replace(/\d{5,}/g, '#####').slice(0, 4000),
    };
}
"""


def _retratar_filtro_pix(page) -> None:
    """Grava no diagnostico.log como estava o filtro quando "Período" não
    marcou. Nunca levanta: é só a pista para a próxima correção."""
    try:
        retrato = page.evaluate(JS_RETRATO_DO_FILTRO_PIX)
        log.warning("Pix: 'Período' não marcou. Retrato do filtro: %s",
                    retrato)
    except Exception:                                    # noqa: BLE001
        log.warning("Pix: 'Período' não marcou, e o retrato do filtro "
                    "também falhou", exc_info=True)


def _selecionar_periodo_pix(page) -> None:
    """Liga o rádio "Período" (`input[name=selecao][value="2"]`) — a tela
    nasce no rádio "Selecione o mês" (`value="1"`), que deixa Inicial/Final
    desabilitados.

    **Clica na caixa do PrimeNG, não no `input`** (ver
    `SEL_CAIXA_PERIODO_PIX`). Duas rodadas de 11/09/2026 erraram o alvo: a
    v2.0.190 mirou o `input` escondido e esperou 45s por "element is not
    visible"; a v2.0.192 procurou a bolinha do componente do Sicoob
    (`span.checkmark`), que esta tela não tem, e o clique nativo no rótulo
    também não destravou as datas.

    Três jeitos, do mais humano ao mais cru — o clique de mouse na caixa, o
    `click()` do DOM na caixa (vale mesmo fora da área visível) e o clique
    nativo no rótulo — e **a prova é a data destravar**, não o clique: o lugar
    errado não dá erro e não marca nada. Sem destravar, desiste em segundos
    com um motivo, e o retrato do filtro vai para o diagnostico.log.

    Não clica no TEXTO "Período": não há `<label>` ligando o texto ao rádio,
    e `page.locator("text=Período")` foi exatamente o que ficou preso 45s
    tentando achar "Inicial"/"Final" (ver o docstring de
    `_preencher_data_pix`) — o mesmo defeito, num campo vizinho."""
    from playwright.sync_api import Error as PlaywrightError

    caixa = page.locator(SEL_CAIXA_PERIODO_PIX).first
    radio = page.locator(SEL_PERIODO_PIX).first
    liberada = page.locator(SEL_DATA_INICIAL_LIBERADA).first

    # `timeout` em todos: sem ele, um alvo que não existe espera os 45s do
    # contexto — foi assim que as duas primeiras versões gastaram a rodada.
    tentativas = (
        lambda: caixa.click(timeout=5000),
        lambda: caixa.evaluate("el => el.click()", timeout=3000),
        lambda: radio.evaluate(JS_CLICAR_RADIO, timeout=3000),
    )
    for tentar in tentativas:
        try:
            tentar()
            liberada.wait_for(timeout=4000)
            return
        except PlaywrightError:
            continue       # o próximo jeito de marcar; o fim do laço avisa
    _retratar_filtro_pix(page)
    raise SicoobFalhou('não consegui marcar "Período" na tela de Pix '
                       "(as datas continuaram travadas; detalhes no "
                       "diagnostico.log)")


def _preencher_data_pix(page, campo_nome: str, valor: str) -> None:
    """Preenche `dataInicial`/`dataFinal` pelo NAME real do campo, tecla a
    tecla — o mesmo cuidado do `aplicar_filtro_datas` do Inter: campo de
    data reage mal a um valor posto de uma vez só (`fill`).

    **Por que não por rótulo.** A primeira versão usava
    `get_by_label`/`text=Inicial`, e as duas travaram 45s tentando achar o
    campo: "Inicial" e "Final" são só o `placeholder` do `<input>` — não há
    `<label>` associado (nem por `for`/`id`, nem por texto visível), e
    `text=` do Playwright só enxerga texto que RENDERIZA na página, nunca
    atributo. Medido lendo o HTML de verdade em 11/09/2026 (o `outerHTML` de
    cada campo, copiado do console do navegador): os inputs têm
    `name="dataInicial"`/`name="dataFinal"` fixos, e é isso que se usa
    agora.

    O `Tab` no fim fecha o calendário que o campo abre ao receber o clique:
    aberto, ele fica por cima do campo seguinte e do Consultar, e o clique
    neles esperaria 45s pelo "outro elemento intercepta o ponteiro"."""
    campo = page.locator(f'input[name="{campo_nome}"]')
    campo.click()
    campo.press("Control+a")
    campo.press("Delete")
    campo.type(valor, delay=40)
    campo.press("Tab")


_RE_BOTAO_OK = re.compile(r"^\s*ok\s*$", re.IGNORECASE)


def _fechar_aviso_pix(page, tempo_ms: int = 3000) -> bool:
    """Fecha o aviso de "nenhum Pix no período" pelo "Ok" dele.

    Visto na rodada de 11/09/2026 (v2.0.194): sem Pix no período, a tela
    abre um aviso modal e só segue depois do "Ok". Aberto, ele fica por cima
    do ⇄ e do filtro da conta seguinte — foi a pessoa quem teve de clicar.

    Acha o botão pelo PAPEL e pelo nome ("Ok", sem caixa), e só entre os
    VISÍVEIS: modal fechado é `display:none` e não entra na conta. O HTML
    desse aviso ainda não foi lido, por isso o Esc é o plano B. Nunca
    levanta: um aviso que não fecha vira, no pior caso, o clique à mão de
    antes."""
    from playwright.sync_api import Error as PlaywrightError

    botao = page.get_by_role("button", name=_RE_BOTAO_OK).first
    try:
        botao.wait_for(state="visible", timeout=tempo_ms)
        botao.click(timeout=3000)
        return True
    except PlaywrightError:
        pass       # sem aviso na tela, ou sem "Ok": o Esc logo abaixo
    try:
        page.keyboard.press("Escape")
    except PlaywrightError:
        log.warning("Pix: o aviso de período vazio não fechou", exc_info=True)
    return False


def listar_pix(page, inicio: str, fim: str, tempo: float = 15.0) -> list:
    """Os Pix enviados no período, pedidos pela PRÓPRIA tela de Pix.

    Não monta a URL da API à mão: `numCooperativa`, `numCpfCnpj` e o formato
    exato de `dataInicial`/`dataFinal` só a tela sabe montar — dependem da
    sessão e do fuso do navegador, e chutar um deles arrisca pedir o Pix de
    OUTRA conta sem nada denunciar. Em vez disso, preenche o filtro de
    verdade (Período, Inicial, Final) e lê a resposta que a própria tela
    recebeu ao clicar Consultar."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    ir_para_pix(page)
    _selecionar_periodo_pix(page)
    _preencher_data_pix(page, "dataInicial", inicio)
    _preencher_data_pix(page, "dataFinal", fim)
    botao = page.locator('button[data-content-label="Consultar"]').first
    if botao.count() == 0:
        raise SicoobFalhou("não achei o botão Consultar na tela de Pix")
    try:
        with page.expect_response(
                lambda r: "/api/pix/lancamentos" in r.url
                         and "/comprovante" not in r.url,
                timeout=tempo * 1000) as resposta:
            botao.click()
    except PlaywrightTimeout:
        _fechar_aviso_pix(page, tempo_ms=1500)
        raise SicoobFalhou(
            f"a tela de Pix não respondeu ao filtro em {tempo:.0f}s")
    if resposta.value.status >= 400:
        _fechar_aviso_pix(page, tempo_ms=1500)
        raise SicoobFalhou(
            f"a tela de Pix respondeu {resposta.value.status} ao filtro")
    try:
        corpo = resposta.value.json()
    except Exception:                                    # noqa: BLE001
        corpo = None       # corpo vazio: é como o período sem Pix pode vir
    itens = (corpo or {}).get("lancamentos") or []
    if not itens:
        # O período vazio abre um aviso modal por cima de tudo; sem fechá-lo,
        # a troca de conta seguinte fica esperando atrás dele.
        _fechar_aviso_pix(page)
    return itens


def detalhar_pix(page, item: dict) -> dict:
    """O detalhe de UM Pix — pagador, destinatário, valor, data, id.

    Diferente do `detalhar` dos Comprovantes comuns: aqui o Sicoob devolve
    JSON estruturado, não HTML pronto — é a própria tela quem MONTA o
    comprovante a partir dele, e é o que permite montar o PDF sem abrir a
    modal na tela (ver `html_do_comprovante_pix`)."""
    id_ = item.get("id") or ""
    url = f"{BASE}/api/pix/lancamentos/{id_}/comprovante?isDevolucaoPix=false"
    resposta = page.evaluate(_JS_API, [url, "GET", None])
    if resposta.get("erro"):
        dito = (resposta.get("corpo") or "").strip()
        raise SicoobFalhou("o comprovante de Pix falhou: " + resposta["erro"]
                           + (f" — {dito[:160]}" if dito else ""))
    return resposta.get("dado") or {}


def _mascarar_documento(doc: str) -> str:
    """Mascara CPF/CNPJ como o próprio Sicoob mostra no comprovante —
    `***.865.821-**` (CPF) ou `**.750.602/0001-**` (CNPJ): os dígitos das
    pontas saem cobertos, e o miolo — que sozinho não identifica ninguém —
    continua visível. Medido no comprovante de 10/09/2026."""
    digitos = re.sub(r"\D", "", doc or "")
    if len(digitos) == 14:                                   # CNPJ
        return f"**.{digitos[2:5]}.{digitos[5:8]}/{digitos[8:12]}-**"
    if len(digitos) == 11:                                   # CPF
        return f"***.{digitos[3:6]}.{digitos[6:9]}-**"
    return doc or ""


def _hora_pix(texto: str) -> str:
    """`"2026-09-08 17:57:29.63"` -> `"17:57:29"`. "" quando não há hora."""
    achado = re.search(r"\d{2}:\d{2}:\d{2}", str(texto or ""))
    return achado.group(0) if achado else ""


def nome_do_pix_sicoob(item: dict) -> str:
    """`SICOOB-PIX_2026-09-08_1208-36_E04388688...gfJ0.pdf` — provisório,
    até `nome_final.renomear` trocar pelo padrão do Renomear."""
    campos = nome_final.do_sicoob_pix(item)
    dia = "-".join(reversed(campos["data"].split("/"))) if campos["data"] \
        else "0000-00-00"
    valor = (campos["valor"] or "0,00").replace(".", "").replace(",", "-")
    ident = re.sub(r"[^A-Za-z0-9]+", "-",
                   str(item.get("id") or "")).strip("-")[:24]
    return f"SICOOB-PIX_{dia}_{valor}_{ident}.pdf".replace("__", "_")


def html_do_comprovante_pix(detalhe: dict) -> str:
    """Monta o comprovante de Pix no formato que a tela mostra — o Sicoob
    não entrega HTML pronto para esta tela (ao contrário dos Comprovantes
    comuns): só os dados. `detalhar_pix` traz o JSON; esta função desenha.

    HTML e CSS embutidos, sem NENHUM recurso externo — ao contrário do
    comprovante dos Comprovantes comuns, este nunca depende do `<base
    href>` (`_com_base_href`) para ficar legível, porque não referencia CSS
    nenhum de fora."""
    origem = detalhe.get("origem") or {}
    destino = detalhe.get("destino") or {}
    banco_origem = (origem.get("banco") or {}).get("NomeBanco", "")
    banco_destino = (destino.get("banco") or {}).get("NomeBanco", "")
    campos = nome_final.do_sicoob_pix(detalhe)
    quando = nome_final.momento_do_pix_sicoob(detalhe)
    data_pagamento = f"{campos['data']} {_hora_pix(quando)}".strip()
    situacao = ("Finalizado com sucesso"
               if detalhe.get("estado") == "FINALIZADO_SUCESSO"
               else detalhe.get("estado") or "")
    tipo_pagamento = _MEIO_INICIACAO_PIX.get(detalhe.get("meioIniciacaoPix"),
                                             "Pix enviado")

    def linha(rotulo, valor):
        return (f'<tr><td class="rotulo">{html.escape(rotulo)}</td>'
               f'<td>{html.escape(str(valor))}</td></tr>')

    def secao(titulo):
        return f'<tr><td class="secao" colspan="2">{html.escape(titulo)}</td></tr>'

    linhas = "".join((
        linha("Tipo Pagamento", tipo_pagamento),
        secao("Pagador"),
        linha("Instituição", banco_origem),
        linha("Nome", origem.get("nome") or ""),
        linha("CPF/CNPJ", _mascarar_documento(origem.get("cpfCnpj") or "")),
        secao("Destinatário"),
        linha("Nome", destino.get("nome") or ""),
        linha("CPF/CNPJ", _mascarar_documento(destino.get("cpfCnpj") or "")),
        linha("Instituição/Banco", banco_destino),
        secao("Dados do pagamento"),
        linha("Data do pagamento", data_pagamento),
        linha("Valor", f"R$ {campos['valor']}" if campos["valor"] else ""),
        linha("Descrição", campos["desc"]) if campos["desc"] else "",
        linha("ID Transação", detalhe.get("id") or ""),
        linha("Situação do pagamento", situacao),
    ))
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
body {{ font-family: Arial, Helvetica, sans-serif; font-size: 12px;
       color: #222; margin: 24px; }}
h1 {{ font-size: 13px; margin: 0 0 2px; }}
h2 {{ font-size: 13px; margin: 12px 0 10px; }}
table {{ border-collapse: collapse; width: 100%; }}
td {{ padding: 3px 6px 3px 0; vertical-align: top; }}
td.rotulo {{ font-weight: bold; width: 220px; }}
td.secao {{ font-weight: bold; padding-top: 12px; }}
.rodape {{ margin-top: 24px; font-size: 11px; color: #555; }}
</style></head><body>
<h1>SICOOB - SISTEMA DE COOPERATIVAS DE CRÉDITO DO BRASIL</h1>
<h1>SISBR - SISTEMA DE INFORMÁTICA DO SICOOB</h1>
<h2>COMPROVANTE DE EFETIVAÇÃO DE PAGAMENTO PIX</h2>
<table>{linhas}</table>
<div class="rodape">OUVIDORIA SICOOB : 08007250996</div>
</body></html>"""


def _baixar_pix_da_conta(cli, numero: str, inicio: str, fim: str,
                         destino: Path, resultado: Resultado, *,
                         log=print, registro=None) -> None:
    """A parte de Pix de `baixar_conta`, separada para poder falhar SOZINHA.

    A tela de Pix é nova e não tem, ainda, a mesma prova ao vivo que os
    Comprovantes comuns já têm (ver o docstring do módulo): se ela falhar —
    seletor que mudou, filtro que não abriu —, os Comprovantes já baixados
    continuam valendo. Por isso esta função NUNCA levanta: falhar aqui vira
    aviso no Registro, nunca `resultado.motivo`."""
    try:
        itens = listar_pix(cli.page, inicio, fim)
    except Exception as e:                                   # noqa: BLE001
        log(f"    Pix: {e}")
        return
    resultado.pix_no_periodo = len(itens)
    if not itens:
        log("    Pix: nenhum no período")
        return

    pendentes = []
    for item in itens:
        marca = ja_baixados.chave("sicoob_pix", item.get("id"), numero)
        if registro is not None and registro.tem(marca):
            continue
        pendentes.append(item)
    if len(pendentes) < len(itens):
        log(f"    Pix: {len(itens) - len(pendentes)} já baixado(s) antes")
    if not pendentes:
        return

    log(f"  Pix — {numero}: {len(pendentes)} para baixar")
    for item in pendentes:
        ident = item.get("id") or "?"
        try:
            detalhe = detalhar_pix(cli.page, item)
            corpo_html = html_do_comprovante_pix(detalhe)
            alvo = nome_livre(destino, nome_do_pix_sicoob(detalhe))
            html_para_pdf(cli.ctx, corpo_html, alvo)
            campos = nome_final.do_sicoob_pix(detalhe)
            alvo = nome_final.renomear(alvo, campos)
            resultado.baixados.append(alvo)
            if registro is not None:
                # De onde saiu e quem recebeu: é o que o Anexar usa para não
                # casar este Pix com lançamento de outra conta.
                registro.anotar(
                    ja_baixados.chave("sicoob_pix", ident, numero), alvo,
                    origem=f"SICOOB:{numero}", recebedor=campos["dest"],
                    doc_recebedor=(detalhe.get("destino") or {}).get("cpfCnpj"))
            log(f"    {alvo.name}")
        except Exception as e:                               # noqa: BLE001
            resultado.falhas.append(str(ident))
            log(f"    Pix {ident} falhou ({e}) — seguindo")


#: O motivo de `baixar_conta` quando a conta não está no login aberto. É ele que
#: `baixar_em_varios_logins` reconhece para pedir o QR de OUTRO login.
FORA_DESTE_LOGIN = "a conta não está na lista deste login"


def baixar_em_varios_logins(numeros, abrir_login, baixar, *, parar=lambda: False,
                            avisar=lambda _m: None) -> dict:
    """{número: Resultado} das contas, abrindo quantos logins forem precisos.

    Um login do Sicoob enxerga as contas de UM grupo: as de outra empresa
    (14/09/2026) ficam noutro login, com outro QR Code. Cada
    abertura do Chrome pede o QR de novo, então trocar de login é só fechar
    este Chrome e abrir outro -- sem botão de sair e sem cadastrar "qual
    login" em conta nenhuma (a agência não serve: há conta sem agência
    cadastrada que está no login principal).

    `abrir_login()` devolve um gerenciador de contexto que entrega o cliente já
    logado; `baixar(cli, numero)` devolve o `Resultado`. As contas que saem
    `FORA_DESTE_LOGIN` ficam para o próximo login. Um login que não abre
    NENHUMA das que faltam encerra, para não pedir QR sem fim. Conta que não
    chegou a rodar (Parar) fica fora do dicionário: quem chamou a marca."""
    pendentes = list(numeros)
    resultados: dict = {}
    rodada = 0
    while pendentes and not parar():
        rodada += 1
        if rodada > 1:
            avisar(f"Sicoob: {len(pendentes)} conta(s) não estão no login lido — "
                   "abrindo outro Chrome; leia o QR Code do outro login.")
        faltam, abertas = [], 0
        with abrir_login() as cli:
            for numero in pendentes:
                if parar():
                    break
                r = baixar(cli, numero)
                if r.motivo == FORA_DESTE_LOGIN:
                    faltam.append(numero)
                    continue
                abertas += 1
                resultados[numero] = r
        if parar():
            break
        if not abertas:
            for numero in faltam:
                resultados[numero] = Resultado(
                    conta=numero, motivo="a conta não está em nenhum dos logins lidos")
            break
        pendentes = faltam
    return resultados


def baixar_conta(cli, numero: str, inicio: str, fim: str, pasta,
                 log=print, registro=None) -> Resultado:
    """Os comprovantes de UMA conta, com ela já acessível pelo login aberto."""
    resultado = Resultado(conta=numero)
    destino = Path(pasta)
    try:
        if not cli.acessar_conta(numero):
            resultado.motivo = FORA_DESTE_LOGIN
            return resultado
        ir_para_comprovantes(cli.page)

        # CONFERIR antes de pedir o dado. O `consultar` não recebe a conta —
        # ela é implícita na sessão —, então pedir com a conta errada aberta
        # devolve o comprovante DE OUTRA e nada na resposta denuncia isso. Os
        # arquivos sairiam com o nome certo e o conteúdo de outra empresa.
        aberta = conta_aberta(cli.page)
        if not mesma_conta(numero, aberta):
            resultado.motivo = (
                f"pedi a conta {numero} e a tela está em "
                f"{aberta or '(não consegui ler)'} — não vou baixar o "
                "comprovante de outra conta com o nome desta")
            return resultado

        # Os comuns e o Pix são telas e APIs separadas: a falha de um não
        # pode levar o outro. Em 25/09/2026 a lista dos comuns deu 500 e,
        # com ela levantando daqui, o Pix -- que funcionava -- nem foi
        # tentado em conta nenhuma. A falha continua virando o motivo da
        # conta, só que DEPOIS do Pix.
        falha_dos_comuns = ""
        try:
            brutos = listar(cli.page, inicio, fim, avisar=log)
            sem_pix_itens = sem_pix(brutos)
            n_pix_tirados = len(brutos) - len(sem_pix_itens)
            if n_pix_tirados:
                log(f"    {n_pix_tirados} Pix ficam para o Extrato Pix")
            itens = so_efetivados(sem_pix_itens)
            no_periodo = [i for i in itens if dentro_do_periodo(i, inicio, fim)]
            resultado.no_periodo = len(no_periodo)
            log(f"  {numero}: {len(itens)} efetivados · {len(no_periodo)} no período")

            # `if no_periodo:` -- e não um `return` antecipado como este bloco
            # tinha antes: sem comprovante NENHUM aqui não quer dizer que não há
            # Pix, e o Pix precisa continuar sendo tentado logo abaixo.
            if no_periodo:
                pendentes = []
                for item in no_periodo:
                    marca = ja_baixados.chave("sicoob", item.get("idAgendamento"),
                                              numero)
                    if registro is not None and registro.tem(marca):
                        continue
                    pendentes.append(item)
                if len(pendentes) < len(no_periodo):
                    log(f"    {len(no_periodo) - len(pendentes)} já baixado(s) antes")

                for item, pagina in detalhar(cli.page, pendentes):
                    try:
                        alvo = nome_livre(destino, nome_do_comprovante(item, numero))
                        gravar_comprovante(cli.ctx, pagina, alvo)
                        # O favorecido e a Observação só existem DENTRO do
                        # comprovante — a lista do Sicoob não os traz. Por isso
                        # aqui o PDF é lido, e no Inter não: lá o JSON já tem tudo.
                        texto = nome_final.texto_do_pdf(alvo)
                        campos = nome_final.do_sicoob(item, texto)
                        alvo = nome_final.renomear(alvo, campos)
                        resultado.baixados.append(alvo)
                        if registro is not None:
                            registro.anotar(
                                ja_baixados.chave("sicoob",
                                                  item.get("idAgendamento"),
                                                  numero), alvo,
                                origem=f"SICOOB:{numero}", recebedor=campos["dest"],
                                doc_recebedor=nome_final.documento_de_quem_recebeu(texto))
                        log(f"    {alvo.name}")
                    except Exception as e:                       # noqa: BLE001
                        ident = item.get("idAgendamento") or "?"
                        resultado.falhas.append(str(ident))
                        log(f"    {ident} falhou ({e}) — seguindo")
        except SicoobFalhou as e:
            falha_dos_comuns = str(e)
            log(f"  {numero}: comprovantes comuns — {e}")

        # A conta certa já foi confirmada aberta (as duas checagens de cima
        # passaram) -- é a partir daqui que também vale pedir o Pix dela.
        # `_baixar_pix_da_conta` nunca levanta: uma falha nela não pode
        # apagar um resultado de Comprovantes que já deu certo, então ela
        # fica DENTRO deste `try` só para herdar o `cli`/`destino` já em
        # mãos, não para ser pega pelos `except` abaixo.
        _baixar_pix_da_conta(cli, numero, inicio, fim, destino, resultado,
                             log=log, registro=registro)
        if falha_dos_comuns:
            resultado.motivo = falha_dos_comuns
    except SicoobFalhou as e:
        resultado.motivo = str(e)
    except Exception as e:                                   # noqa: BLE001
        resultado.motivo = f"erro inesperado: {e}"
    return resultado
