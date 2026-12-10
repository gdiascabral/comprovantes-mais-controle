# -*- coding: utf-8 -*-
"""
Playwright sobre o SicoobNet Empresarial.

O login é MANUAL, por decisão de projeto: a tela tem reCAPTCHA, e nada aqui
tenta contorná-lo. O cliente abre o navegador, espera a pessoa entrar e assume
o controle depois que a sessão já está aberta — o trabalho automatizado é o
repetitivo (percorrer 13 contas), não o que exige credencial.

Navegador próprio, separado do Mais Controle: são sites e logins diferentes, e
o Playwright síncrono não divide thread entre eles (ver CLAUDE.md).

Armadilhas resolvidas aqui:

- **O PDF não é download.** O botão chama `window.print()` e abre o diálogo do
  Windows. Neutralizamos o `print()` e geramos o arquivo por `Page.printToPDF`
  do CDP — `page.pdf()` do Playwright recusa navegador com janela. Mesma
  solução de `relatorios/extrato_mc.py`.
- **O período não aceita digitação.** É um datepicker de intervalo, mas tem
  `select` de mês e de ano: dá para escolher direto, sem navegar mês a mês
  pelas setas. O `select` de mês é 0-indexed (julho = "6").
- **Classes `ng-tns-c97-35` são geradas por build** e mudam sem aviso. Todo
  seletor daqui ancora em texto, `role` ou classe estável do PrimeNG.
"""
import base64
import json
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from . import sicoob_config as cfg

import util

_norm = util.norm_espaco

# A sessão do Sicoob expira por inatividade (~20 min), mas cada interação
# renova. Como o robô nunca fica parado, o timeout generoso só cobre lentidão.
TEMPO_PADRAO = 45_000
TEMPO_LOGIN = 10 * 60 * 1000        # a pessoa precisa digitar e passar o captcha
#: O clique no ⇄. Curto: se algo o cobre, esperar os 45s não o descobre —
#: o que resolve é recarregar (`ir_para_selecao`).
TEMPO_CLIQUE = 10_000

RE_CONTA = re.compile(r"\b(\d{2}\.\d{3}-\d)\b")

#: A verificação "Verificando se você é humano" da Cloudflare, que o Sicoob
#: pôs na frente do internet banking em 07/12/2026 (403 + `Cf-Mitigated:
#: challenge`). No Chrome do app a primeira passagem levou ~2 min e depois o
#: perfil guarda o `cf_clearance`; o banco pode pedir de novo a qualquer
#: momento (Chrome atualizado, IP novo). Dois sinais da página do desafio: o
#: título com JavaScript ("Um momento..."/"Just a moment...") e o elemento
#: que ela tem com ou sem JavaScript. NÃO usar o script
#: `/cdn-cgi/challenge-platform/`: a Cloudflare o injeta também nas páginas
#: normais de um site protegido, e o robô esperaria para sempre.
TITULOS_CLOUDFLARE = ("um momento", "just a moment")
SEL_CLOUDFLARE = "#challenge-error-text, #challenge-form, #challenge-stage"
#: Quanto esperar o desafio no meio da rodada. No login vale o TEMPO_LOGIN.
TEMPO_CLOUDFLARE = 5 * 60 * 1000

#: Abrir a tela de login. Em 10/12/2026 a Prova de saldos parou nas 24 contas
#: com "Timeout 45000ms exceeded" ANTES de pedir o login: o `goto` esperava a
#: página carregar por inteiro (evento `load`), e algum recurso do SicoobNet
#: não terminou em 45 s — a tela estava ali, o robô é que desistiu. O login
#: só precisa do endereço aberto (`domcontentloaded`); quem espera a pessoa
#: entrar é o `wait_for_selector` de 10 min. Estourou mesmo assim? Se o
#: Chrome já está no Sicoob, segue esperando o login; se nem saiu da aba em
#: branco, tenta abrir mais uma vez e, aí sim, para com um recado claro.
TEMPO_ABRIR_LOGIN = 90_000
SICOOB_NAO_ABRIU = ("O site do Sicoob não abriu (tentei duas vezes, {s} s cada). "
                    "Confira a internet e tente de novo.")

#: O que prova que a pessoa entrou. Na tela antiga o login cai na lista de
#: contas (`div.seletor-conta`); na tela "Novo" (o interruptor no topo do IB)
#: cai direto na Home, e a lista só aparece quando se clica no ⇄ — ali o sinal
#: é o cabeçalho com a conta aberta. Esperar só pela lista deixava o robô
#: parado na Home até a pessoa clicar no ⇄ (11/09/2026).
SINAIS_DE_LOGIN = "div.seletor-conta, .info-cliente-chave"

#: O ⇄ do cabeçalho da tela "Novo". `icone` é atributo fixo do componente, e
#: não classe gerada por build — lido do HTML real em 11/09/2026.
SEL_TROCAR_CONTA_NOVO = 'sicoob-new-header ib-sicoob-icon[icone="arrow-lr"]'

#: Os dois lugares onde a tela escreve a conta aberta. `novo` volta `null`
#: quando o cabeçalho da tela "Novo" não existe: é assim que se sabe que a
#: tela é a antiga.
JS_TEXTOS_DA_CONTA = """
() => {
    const novo = document.querySelector('.info-cliente-chave');
    return {novo: novo ? (novo.innerText || '') : null,
            corpo: document.body.innerText || ''};
}
"""

#: O aviso do banco (SweetAlert2) que aparece por cima da Home depois do
#: login. Ele cobre o ⇄, e o clique ficava esperando os 45s até estourar:
#: foi o que derrubou a 1ª conferência de agendamentos pelo app, em
#: 20/10/2026, antes da primeira conta. Os scripts da prova de 15/10 já o
#: fechavam à mão; o app não.
SEL_AVISO = ".swal2-container"

#: Os únicos botões com que o robô fecha o aviso, e só quando é o ÚNICO
#: botão visível. Botão que CONFIRMA alguma coisa ("Sim", "Assinar", ou o
#: "OK" de um par OK/Cancelar) nunca é clicado: vai Esc, que no SweetAlert2
#: é sempre "dispensar".
BOTOES_DE_FECHAR_AVISO = ("OK", "FECHAR", "ENTENDI")

_RE_CONTA_NOVO = re.compile(r"\|\s*(\d[\d.]*[-–—]\d)\s*\|")
_RE_CONTA_ANTIGA = re.compile(r"CONTA\s+(\d[\d.]*-\d)")


def conta_do_cabecalho(novo: str | None, corpo: str) -> str:
    """Qual conta a tela diz estar aberta, lida do texto. "" se não achar.

    Tela "Novo": `3299 | 50.019-4 | PJ  | HB2744`, no `.info-cliente-chave`.
    Tela antiga: `SICOOB ENGECRED 3299 CONTA 50.019-4 / PJ`, no corpo.

    Pura de propósito, e UMA: quem confere a conta antes de baixar
    (`baixar_comprovantes.sicoob_baixar.conta_aberta`) lê por aqui. A leitura
    que só conhecia a tela antiga recusou a primeira conta da rodada de
    11/09/2026 com "a tela está em (não consegui ler)" — o número estava no
    cabeçalho, escrito do outro jeito."""
    achado = (_RE_CONTA_NOVO.search(novo or "")
              or _RE_CONTA_ANTIGA.search(corpo or ""))
    return achado.group(1) if achado else ""


# ------------------------------------------------------- Chrome de verdade
#
# Desde 07/12/2026 a Cloudflare do Sicoob recusa (403 `cf-mitigated:
# challenge`) as chamadas internas da página — `/sicoobnet/api/parametros`,
# `/usuario`, `/public/api/app/config` — quando o Chrome foi aberto pelo
# `launch_persistent_context` do Playwright (`navigator.webdriver` = true e os
# ~30 argumentos de automação): a página de login carrega, passa o "você é
# humano?" e mostra "Ocorreu um erro ao executar a operação". Medido em perfil
# temporário, sem login: aberto assim, as três levam 403 e o aviso aparece; o
# MESMO Chrome aberto como programa comum e conectado por CDP recebe 401/200
# e mostra o QR do login. É o desenho do Chrome central do ERP
# (`erp.central`) e da Equatorial: Chrome real, sem disfarce, porta de
# depuração só em 127.0.0.1.
#
# O idioma passa a ser responsabilidade NOSSA: o `locale="pt-BR"` era do
# Playwright, e o perfil do app guarda `intl.accept_languages` = pt-PT — com
# ele o banco não reconhece o PC (05/10/2026, ver o comentário do
# `__enter__`). Por isso o perfil é regravado em pt-BR ANTES de abrir, e o
# idioma é conferido ANTES de ir ao banco: errado, nada vai ao Sicoob.

IDIOMAS_DO_PERFIL = "pt-BR,pt"
#: Quanto esperar o Chrome escrever a porta de depuração no perfil.
PRAZO_CHROME = 30.0
#: Quanto esperar o Chrome fechar sozinho depois do `Browser.close`.
PRAZO_FECHAR = 15.0


class ChromeNaoAbriu(RuntimeError):
    """O Chrome do Sicoob não abriu (ou outra janela dele já está aberta)."""


class IdiomaErrado(RuntimeError):
    """O Chrome abriu num idioma que faria o banco não reconhecer o PC."""


def fixar_idioma_do_perfil(pasta: Path) -> bool:
    """Grava pt-BR como idioma das páginas no perfil (Chrome FECHADO). True se
    mudou algo. Só mexe nas duas chaves de `intl`; o resto fica como está."""
    arq = Path(pasta) / "Default" / "Preferences"
    if not arq.exists():
        return False
    dados = json.loads(arq.read_text(encoding="utf-8"))
    intl = dados.setdefault("intl", {})
    if (intl.get("accept_languages") == IDIOMAS_DO_PERFIL
            and intl.get("selected_languages") == IDIOMAS_DO_PERFIL):
        return False
    intl["accept_languages"] = IDIOMAS_DO_PERFIL
    intl["selected_languages"] = IDIOMAS_DO_PERFIL
    arq.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    return True


def porta_livre() -> int:
    """Uma porta livre em 127.0.0.1, escolhida por NÓS (ver `argumentos_chrome`)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def argumentos_chrome(exe: str, pasta: Path, porta: int) -> list[str]:
    """Os argumentos do Chrome do Sicoob. Nada de `--enable-automation`,
    `--no-sandbox` ou `--disable-extensions`: a extensão do Sicoob tem de
    rodar. A porta é FIXA e escolhida por nós: com `--remote-debugging-port=0`
    o Chrome 158 se marca como automatizado (`navigator.webdriver` = true) e
    a Cloudflare volta a recusar — medido em 07/12/2026, mesma máquina, só
    isto mudando: porta 0 = true e o aviso de erro; porta fixa = false e o QR
    do login."""
    if not porta:
        raise ValueError("porta 0 marca o Chrome como automatizado")
    return [exe,
            f"--remote-debugging-port={porta}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={pasta}",
            "--lang=pt-BR", f"--accept-lang={IDIOMAS_DO_PERFIL}",
            "--no-first-run", "--no-default-browser-check",
            "--start-maximized",
            "about:blank"]


def _cdp_responde(endereco: str) -> bool:
    try:
        with urllib.request.urlopen(f"{endereco}/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def abrir_chrome(pasta: Path, *, popen=subprocess.Popen, exe: str | None = None,
                 porta: int | None = None, responde=_cdp_responde,
                 prazo: float = PRAZO_CHROME, dormir=time.sleep):
    """Abre o Chrome no perfil e devolve `(processo, endereço_cdp)`."""
    if exe is None:
        from erp.central import localizar_chrome
        exe = localizar_chrome()
    porta = porta or porta_livre()
    endereco = f"http://127.0.0.1:{porta}"
    proc = popen(argumentos_chrome(exe, pasta, porta))
    limite = time.monotonic() + prazo
    while time.monotonic() < limite:
        if responde(endereco):
            return proc, endereco
        if proc.poll() is not None:
            # O chrome.exe entregou a vez a uma janela que já usa o perfil.
            raise ChromeNaoAbriu(
                "O Chrome do Sicoob já está aberto. Feche a janela do Sicoob "
                "e tente de novo.")
        dormir(0.25)
    proc.terminate()
    raise ChromeNaoAbriu("O Chrome do Sicoob não abriu a tempo. Tente de novo.")

class SessaoPerdida(RuntimeError):
    """Caímos para a tela de login no meio do trabalho."""


class DesafioCloudflare(SessaoPerdida):
    """A verificação da Cloudflare não terminou no prazo. É uma SessaoPerdida
    para que quem já trata a sessão caída pare a rodada do mesmo jeito, com
    esta mensagem no lugar."""


class SicoobClient:
    def __init__(self, log=print, cdp_url: str | None = None, headless: bool = False):
        self.log = log
        self._cdp_url = cdp_url        # desenvolvimento: usa um Chrome já aberto
        self._headless = headless
        self._pw = None
        self._browser = None
        self._proc = None              # o chrome.exe que NÓS abrimos
        self.ctx = None
        self.page = None

    # ------------------------------------------------------------ ciclo

    def __enter__(self):
        self._pw = sync_playwright().start()
        if self._cdp_url:
            # Só para desenvolvimento: aproveita uma sessão já aberta à mão.
            self._browser = self._pw.chromium.connect_over_cdp(self._cdp_url)
            self.ctx = self._browser.contexts[0]
            self.page = self.ctx.pages[-1]
        else:
            cfg.PASTA_PERFIL_CHROME.mkdir(parents=True, exist_ok=True)
            # O Playwright põe `--disable-extensions` nos argumentos padrão, e
            # o Sicoob pede a extensão "Sicoob Internet Banking" no login. Com
            # a flag, a Chrome Web Store recusa com "a instalação não está
            # ativada" — e, mesmo já instalada, a extensão ficaria desligada a
            # cada execução. Tirá-la é o que torna o perfil persistente útil
            # aqui: instala-se uma vez, à mão, e vale para as próximas.
            # O Chrome 152 cai no 1º download de um perfil já usado — e o
            # extrato é um download. Ver `util.limpar_historico_de_downloads`.
            util.limpar_historico_de_downloads(cfg.PASTA_PERFIL_CHROME)
            # O idioma é FIXO em português do Brasil, e não o que o perfil
            # disser. O Sicoob reconhece o "PC cadastrado" por um retrato que
            # inclui `navigator.language`; em 05/10/2026 o perfil do app estava
            # com o idioma das páginas vazio, o Chrome caiu em pt-PT e o banco
            # passou a pedir o cadastro do PC a cada login — e só aceita UM PC
            # por usuário. Provado ao vivo mudando só isto: com pt-PT o
            # "identificar dispositivo" responde 3 (desconhecido), com pt-BR
            # responde 2 (reconhecido). Desde 07/12/2026 quem segura isso é
            # `fixar_idioma_do_perfil` + `--lang`/`--accept-lang` + a
            # conferência de `navigator.language` antes de ir ao banco.
            if self._headless:
                # Sem janela só sobra o Playwright (a Cloudflare o recusa, ver
                # "Chrome de verdade"); ninguém do app abre assim hoje.
                self.ctx = self._pw.chromium.launch_persistent_context(
                    str(cfg.PASTA_PERFIL_CHROME), channel="chrome",
                    headless=True, accept_downloads=True,
                    ignore_default_args=["--disable-extensions"],
                    chromium_sandbox=True, args=["--lang=pt-BR"],
                    locale="pt-BR", no_viewport=True)
                self.page = (self.ctx.pages[0] if self.ctx.pages
                             else self.ctx.new_page())
            else:
                self._abrir_chrome_de_verdade()
        self.ctx.set_default_timeout(TEMPO_PADRAO)
        return self

    def _abrir_chrome_de_verdade(self):
        """Falhou no meio? Fecha o que abriu antes de levantar: o `__exit__`
        não roda quando o `__enter__` levanta."""
        try:
            self._abrir_e_conferir()
        except BaseException:
            self.fechar()
            raise

    def _abrir_e_conferir(self):
        try:
            if fixar_idioma_do_perfil(cfg.PASTA_PERFIL_CHROME):
                self.log("Idioma do perfil do Sicoob acertado para pt-BR.")
        except (OSError, ValueError) as e:
            self.log(f"Não consegui gravar o idioma do perfil ({e}); confiro "
                     f"no Chrome antes de ir ao banco.")
        self._proc, endereco = abrir_chrome(cfg.PASTA_PERFIL_CHROME)
        self._browser = self._pw.chromium.connect_over_cdp(endereco)
        self.ctx = self._browser.contexts[0]
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        idioma, robo = self.page.evaluate(
            "[navigator.language, navigator.webdriver]")
        if robo:
            raise ChromeNaoAbriu(
                "O Chrome do Sicoob abriu marcado como automatizado; o banco "
                "recusaria. Nada foi ao banco — avise o suporte do app.")
        if idioma != "pt-BR":
            raise IdiomaErrado(
                f"O Chrome do Sicoob abriu em {idioma}, e não em pt-BR: assim o "
                f"banco pediria o cadastro do PC de novo. Nada foi ao banco.")

    def __exit__(self, *exc):
        self.fechar()

    def fechar(self):
        # O Chrome que nós abrimos fecha pelo próprio Chrome (`Browser.close`),
        # e não pelo `terminate`: é assim que ele grava cookies e o
        # `cf_clearance` no perfil. Desconectar do CDP sozinho o deixaria
        # aberto. Só sobra o `terminate` se ele não fechar no prazo.
        if self._proc is not None and self._browser is not None:
            try:
                self._browser.new_browser_cdp_session().send("Browser.close")
            except Exception:
                pass
        for alvo, metodo in ((None if self._proc else self.ctx, "close"),
                             (self._browser, "close"), (self._pw, "stop")):
            try:
                if alvo is not None:
                    getattr(alvo, metodo)()
            except Exception:
                pass                    # fechando: erro aqui não interessa
        if self._proc is not None:
            try:
                self._proc.wait(timeout=PRAZO_FECHAR)
            except Exception:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
        self._pw = self._browser = self.ctx = self.page = self._proc = None

    # ------------------------------------------------------------- login

    def aguardar_login(self, tempo: int = TEMPO_LOGIN):
        """Abre a tela de login, espera a pessoa entrar e deixa a lista de
        contas na tela.

        O sinal de que entrou é a lista de contas (tela antiga) OU o cabeçalho
        com a conta aberta (tela "Novo", que cai na Home) — ver
        `SINAIS_DE_LOGIN`. Nos dois casos termina na lista, que é de onde o
        resto do cliente parte. Não mexemos em campo de senha nem no captcha."""
        self._abrir_login()
        self.esperar_cloudflare(tempo)
        if self._logado():
            self.log("Sessão já estava aberta.")
        else:
            self.log("Faça o login no Chrome que abriu (cooperativa, chave e senha).")
            self.log("Assim que você entrar, eu assumo daqui.")
            self.page.wait_for_selector(SINAIS_DE_LOGIN, timeout=tempo)
            self.log("Login concluído.")
        self.ir_para_selecao()

    def _no_sicoob(self) -> bool:
        return str(self.page.url or "").startswith("https://ib.sicoob.com.br")

    def _abrir_login(self, tempo: int = TEMPO_ABRIR_LOGIN) -> None:
        """Abre o endereço do login sem exigir a página 100% carregada (ver
        `TEMPO_ABRIR_LOGIN`). Nunca desiste por lentidão se o Chrome já está
        no Sicoob: a pessoa vê a tela e entra."""
        if self._no_sicoob():
            return
        for vez in (1, 2):
            try:
                self.page.goto(cfg.URL_LOGIN, wait_until="domcontentloaded",
                               timeout=tempo)
                return
            except PWTimeout:
                if self._no_sicoob():
                    self.log("O Sicoob está lento para abrir; a tela de login "
                             "termina de carregar no Chrome — pode entrar.")
                    return
                if vez == 1:
                    self.log("O Sicoob não respondeu; tentando abrir de novo…")
        raise ChromeNaoAbriu(SICOOB_NAO_ABRIU.format(s=tempo // 1000))

    def _na_selecao_de_contas(self) -> bool:
        try:
            return self.page.locator("div.seletor-conta").count() > 0
        except Exception:
            return False

    def _logado(self) -> bool:
        try:
            return self.page.locator(SINAIS_DE_LOGIN).count() > 0
        except Exception:
            return False

    def _em_desafio_cloudflare(self) -> bool | None:
        """True/False se a tela é (ou não) a do desafio da Cloudflare; None
        se a leitura falhou — a página recarrega quando o desafio passa, e um
        erro nesse instante não prova nada."""
        try:
            titulo = _norm(self.page.title() or "").lower()
            if titulo.startswith(TITULOS_CLOUDFLARE):
                return True
            return self.page.locator(SEL_CLOUDFLARE).count() > 0
        except Exception:                                    # noqa: BLE001
            return None

    def esperar_cloudflare(self, tempo: int = TEMPO_CLOUDFLARE) -> bool:
        """Se o Sicoob abriu a verificação da Cloudflare, avisa a pessoa e
        espera ela terminar. False se não havia desafio (custa uma leitura do
        título); True se havia e passou; `DesafioCloudflare` se não passou em
        `tempo` ms. Nunca clica nem mexe na caixa: quem marca, se o banco
        pedir, é a pessoa."""
        if not self._em_desafio_cloudflare():
            return False
        self.log("O Sicoob abriu a verificação da Cloudflare (\"você é "
                 "humano?\"). Aguardando — se aparecer uma caixa no Chrome, "
                 "clique nela.")
        for _ in range(max(1, tempo // 1000)):
            self.page.wait_for_timeout(1000)
            if self._em_desafio_cloudflare() is False:
                self.log("Verificação da Cloudflare concluída.")
                return True
        raise DesafioCloudflare(
            f"A verificação da Cloudflare do Sicoob não terminou em "
            f"{tempo // 60000 or 1} min. Feche o Chrome do Sicoob e tente de "
            f"novo; se continuar, abra o Sicoob no seu Chrome para ver se o "
            f"banco está no ar.")

    def _conferir_sessao(self):
        self.esperar_cloudflare()
        if "#/login" in self.page.url or "#/operador" in self.page.url:
            raise SessaoPerdida("A sessão do Sicoob caiu.")

    # ------------------------------------------------------------ contas

    def ir_para_selecao(self):
        """Volta para a lista de contas, de onde estiver.

        Três caminhos, do mais provado ao mais frouxo: o "Trocar conta" da
        tela antiga, o ⇄ do cabeçalho da tela "Novo" e, sem nenhum dos dois,
        o endereço da seleção. Na tela "Novo" o endereço sozinho deixou a
        segunda conta da rodada de 11/09/2026 esperando 45s pela lista, e o
        ⇄ foi o que a pessoa clicou para a rodada andar.

        Se a lista não abrir, recarrega a página e tenta UMA vez mais: na tela
        "Novo" o cabeçalho com o ⇄ some depois de várias trocas, e o aviso do
        banco pode chegar depois do primeiro olhar (15 e 20/10/2026)."""
        if self._na_selecao_de_contas():
            return
        try:
            self._abrir_selecao()
        except PWTimeout:
            self._conferir_sessao()   # sessão que caiu não volta com reload
            self.log("A lista de contas não abriu; recarregando a página "
                     "e tentando de novo.")
            self.page.reload()
            self.page.wait_for_timeout(3000)
            self._abrir_selecao()
        self._conferir_sessao()

    def _abrir_selecao(self):
        self._fechar_painel()      # um drawer aberto bloquearia o clique
        self._fechar_aviso()       # o aviso do banco também
        trocar = self.page.locator("a.cursor.texto-trocar-conta")
        trocar_novo = self.page.locator(SEL_TROCAR_CONTA_NOVO)
        if trocar.count():
            trocar.first.click(timeout=TEMPO_CLIQUE)
        elif trocar_novo.count():
            trocar_novo.first.click(timeout=TEMPO_CLIQUE)
        else:
            self.page.goto(cfg.URL_SELECAO_CONTAS)
            self.esperar_cloudflare()
        self.page.wait_for_selector("div.seletor-conta", timeout=TEMPO_PADRAO)

    def _fechar_aviso(self):
        """Fecha o aviso do banco (`SEL_AVISO`), se houver — só com
        `BOTOES_DE_FECHAR_AVISO` ou Esc. Até três seguidos (o banco empilha).
        Nunca levanta: sem aviso, ou se ele sumir no meio, segue a vida."""
        for _ in range(3):
            try:
                caixa = self.page.locator(SEL_AVISO)
                if not caixa.count():
                    return
                texto = _norm(caixa.first.inner_text(timeout=2000))[:160]
                visiveis = caixa.first.locator("button:visible").all()
                # "OK" é também o texto padrão do CONFIRMAR do SweetAlert2:
                # com "Cancelar" ao lado ele confirma. Só um botão visível é
                # aviso de verdade; qualquer outra coisa vai por Esc
                # (revisão de dinheiro, 20/10/2026).
                so_um = (len(visiveis) == 1
                         and _norm(visiveis[0].inner_text(timeout=2000))
                         .upper() in BOTOES_DE_FECHAR_AVISO)
                self.log(f"Fechando um aviso do Sicoob: {texto}")
                if so_um:
                    visiveis[0].click(timeout=5000)
                else:
                    self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(500)
            except Exception:                                # noqa: BLE001
                return

    def listar_contas(self) -> list[str]:
        """Números das contas visíveis na lista, na ordem da tela."""
        self.ir_para_selecao()
        numeros = []
        for texto in self.page.locator("div.seletor-conta").all_inner_texts():
            achado = RE_CONTA.search(texto)
            if achado:
                numeros.append(achado.group(1))
        return numeros

    def acessar_conta(self, numero: str) -> bool:
        """Entra na conta pelo número. False se ela não estiver na lista."""
        self.ir_para_selecao()
        linha = self.page.locator("div.seletor-conta").filter(
            has_text=numero).first
        if not linha.count():
            return False
        botao = linha.get_by_text("Acessar conta", exact=False).first
        (botao if botao.count() else linha).click()
        self.page.wait_for_url(re.compile(r"#/home"), timeout=TEMPO_PADRAO)
        self._conferir_sessao()
        return True

    # ----------------------------------------------------------- extrato

    def abrir_extrato(self):
        self.page.goto(cfg.URL_EXTRATO)
        self.esperar_cloudflare()
        self.page.wait_for_selector("text=Movimentações", timeout=TEMPO_PADRAO)
        self._conferir_sessao()

    def _dropdown(self, rotulo: str, opcao: str):
        """Escolhe um valor num p-dropdown, achando-o pelo RÓTULO.

        A posição fixa (Ordenação = 0, Agrupar = 1...) valia enquanto o banco
        não mexesse na tela. Um dropdown a mais e "Ordenação" vira "Agrupar
        lançamentos": o extrato sairia agrupado, o app não reclamaria de nada e
        o arquivo iria para a pasta certa com o conteúdo errado. Achar pelo
        rótulo custa uma consulta e sobrevive a mudança de ordem.
        """
        campo = self._campo_do_rotulo(rotulo)
        campo.click()
        self.page.locator("p-dropdownitem, .ui-dropdown-item").filter(
            has_text=opcao).first.click()
        self.page.wait_for_timeout(400)

        # Confere o que ficou escrito no campo. Escolher a opção errada aqui
        # não dá erro nenhum — só um extrato diferente do pedido.
        try:
            escolhido = (campo.inner_text(timeout=2000) or "").strip()
        except Exception:
            return
        if escolhido and _norm(opcao) not in _norm(escolhido):
            raise RuntimeError(
                f'não consegui marcar "{opcao}" em "{rotulo}": o campo ficou '
                f'com "{escolhido}". A tela do Sicoob provavelmente mudou.')

    def _campo_do_rotulo(self, rotulo: str):
        """O p-dropdown que está sob o rótulo dado (ou, na falta, por posição).

        A ordem histórica é Ordenação, Agrupar lançamentos, Agrupar por data,
        Tipo de transação — mantida só como último recurso."""
        alvo = self.page.locator(
            f'xpath=//*[contains(normalize-space(.), "{rotulo}")]'
            f'/following::p-dropdown[1]').first
        try:
            if alvo.count() and alvo.is_visible(timeout=2000):
                return alvo
        except Exception:
            pass
        ordem = {"Ordenação": 0, "Agrupar lançamentos": 1,
                 "Agrupar por data": 2, "Tipo de transação": 3}
        return self.page.locator("p-dropdown").nth(ordem[rotulo])

    def definir_ordenacao(self, opcao: str = cfg.ORDENACAO):
        self._dropdown("Ordenação", opcao)

    def definir_periodo(self, ano: int, mes: int):
        """Seleciona o mês fechado (dia 1 ao último dia) no datepicker.

        Usa os `select` de mês e ano em vez das setas: menos cliques e imune a
        quantos meses de distância está o alvo. O `select` de mês é 0-indexed.
        Ao final CONFERE o texto do campo — período errado significaria extrato
        errado arquivado com nome certo, o pior desfecho possível."""
        import calendar
        ultimo = calendar.monthrange(ano, mes)[1]

        self.page.locator("p-calendar input").first.click()
        cal = self.page.locator(".ui-datepicker").first
        cal.wait_for(state="visible", timeout=TEMPO_PADRAO)

        cal.locator("select.ui-datepicker-month").select_option(str(mes - 1))
        cal.locator("select.ui-datepicker-year").select_option(str(ano))
        self.page.wait_for_timeout(300)

        self._clicar_dia(cal, 1)
        self._clicar_dia(cal, ultimo)
        cal.get_by_text("Confirmar", exact=True).click()
        self.page.wait_for_timeout(1500)

        esperado = f"{1:02d}/{mes:02d}/{ano} - {ultimo:02d}/{mes:02d}/{ano}"
        obtido = self.texto_periodo()
        if esperado not in (obtido or ""):
            raise RuntimeError(
                f"O período não ficou como pedido: esperava '{esperado}', "
                f"o campo mostra '{obtido}'.")

    def _clicar_dia(self, cal, dia: int):
        """Clica num dia da grade.

        Os dias do mês exibido são `<a>`; os vizinhos em cinza, que pertencem
        ao mês anterior ou ao seguinte, são `<span>` dentro de
        `td.ui-datepicker-other-month`. Mirar no `<a>` dentro de um `td` que
        NÃO é other-month resolve as duas coisas de uma vez: o elemento certo
        e o mês certo — senão o dia 1 clicado poderia ser o do mês vizinho."""
        alvo = cal.locator(
            f"td:not(.ui-datepicker-other-month) > a:text-is('{dia}')")
        if not alvo.count():
            raise RuntimeError(
                f"não achei o dia {dia} no calendário — o mês exibido pode "
                "estar errado ou o dia está desabilitado")
        alvo.first.click()
        self.page.wait_for_timeout(250)

    def texto_periodo(self) -> str | None:
        campo = self.page.locator("p-calendar input").first
        return campo.input_value() if campo.count() else None

    # --------------------------------------------------------- exportar

    # "Exportar extrato" aparece três vezes quando o painel está aberto: dois
    # botões da página (`primary low`, um no topo e outro no rodapé da lista,
    # que em mês cheio fica a milhares de pixels de distância) e o do painel
    # (`primary high`, desabilitado até um formato ser marcado). A classe
    # separa os dois papéis sem depender de posição na tela.
    _BTN_PAGINA = "button.new-btn-sicoob.primary.low"
    _BTN_PAINEL = "button.new-btn-sicoob.primary.high"

    def _painel_aberto(self) -> bool:
        return self.page.locator(self._BTN_PAINEL).filter(
            has_text="Exportar extrato").count() > 0

    def _abrir_painel_exportacao(self):
        if self._painel_aberto():
            return
        botao = self.page.locator(self._BTN_PAGINA).filter(
            has_text="Exportar extrato").last
        botao.scroll_into_view_if_needed()
        botao.click()
        self.page.wait_for_selector("text=Selecione o formato", timeout=TEMPO_PADRAO)

    def _marcar_formato(self, rotulo: str):
        """Marca o formato do painel.

        O rádio não é PrimeNG: é um componente próprio, `ib-sicoob-input-radio`,
        onde o `input[type=radio]` fica escondido atrás de um `span.checkmark`.
        Só o clique NO checkmark marca. Clicar no texto do rótulo ou no card
        não levanta erro nenhum e deixa o botão de exportar desabilitado — a
        falha só apareceria um passo adiante, por isso `_confirmar_exportacao`
        confere o estado do botão antes de clicar.

        O card também costuma nascer fora da área visível do drawer, daí o
        scroll explícito."""
        rotulo_loc = self.page.locator(
            f'span.home-extrato-titulo-card-exportar:text-is("{rotulo}")')
        if not rotulo_loc.count():
            raise RuntimeError(f"o painel não oferece o formato '{rotulo}'")
        card = self.page.locator("div.home-extrato-card-tipo-export").filter(
            has=rotulo_loc)
        marca = card.locator("span.checkmark").first
        marca.scroll_into_view_if_needed()
        marca.click()
        self.page.wait_for_timeout(400)

    def _confirmar_exportacao(self):
        """O botão do painel só habilita depois que um formato é marcado."""
        botao = self.page.locator(self._BTN_PAINEL).filter(
            has_text="Exportar extrato").first
        if botao.is_disabled():
            raise RuntimeError(
                "o botão de exportar continua desabilitado — o formato não foi "
                "marcado")
        botao.click()

    def _baixar_formato(self, rotulo: str, destino: Path) -> Path:
        """Marca um formato no painel e captura o download."""
        self._abrir_painel_exportacao()
        self._marcar_formato(rotulo)
        with self.page.expect_download(timeout=TEMPO_PADRAO) as espera:
            self._confirmar_exportacao()
        destino.parent.mkdir(parents=True, exist_ok=True)
        espera.value.save_as(str(destino))
        self._fechar_painel()
        return destino

    def exportar_ofx(self, destino: Path) -> Path:
        """Baixa o OFX. O nome que o Sicoob dá é descartável — traz a data de
        hoje, não a conta."""
        return self._baixar_formato(cfg.FORMATO_OFX, destino)

    def exportar_pdf(self, destino: Path) -> Path:
        """Gera o PDF a partir do HTML exportado, NÃO do botão "PDF".

        O botão PDF do painel chama `window.print()` e abre o preview de
        impressão do Chrome, que é **modal**: trava o navegador inteiro e não
        fecha nem por `Target.closeTarget` do CDP — o lote morre ali, e um
        clique distraído manda 4 folhas para a impressora. Substituir
        `window.print` não resolve: o site guarda a referência antes de a
        substituição valer, e o preview abre assim mesmo.

        O painel oferece HTML, que é download comum e traz o MESMO extrato
        formatado (cabeçalho SISBR, conta, período, movimentações). Baixamos
        esse HTML, abrimos numa aba própria e imprimimos com
        `Page.printToPDF`. Sem diálogo nativo, e o PDF sai com o extrato — não
        com a tela do internet banking por baixo do painel, que é o que a
        impressão da própria SPA produzia."""
        import tempfile
        with tempfile.TemporaryDirectory(prefix="sicoob_pdf_") as tmp:
            html = Path(tmp) / "extrato.html"
            self._baixar_formato(cfg.FORMATO_HTML, html)

            aba = self.ctx.new_page()
            try:
                aba.goto(html.as_uri(), wait_until="load")
                aba.wait_for_timeout(800)          # fontes e imagens
                sessao = self.ctx.new_cdp_session(aba)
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

    def _fechar_painel(self):
        """Fecha o painel de exportação.

        Deixá-lo aberto trava a conta seguinte: o painel é um drawer com
        `div.overlay.visivel` por cima da página, e esse overlay intercepta
        todo clique — inclusive o do "Trocar conta". Clicar no próprio overlay
        (longe do drawer, que fica à direita) fecha o painel."""
        overlay = self.page.locator("div.overlay.visivel")
        if overlay.count():
            try:
                overlay.first.click(position={"x": 5, "y": 5})
                self.page.wait_for_timeout(600)
            except PWTimeout:
                pass
        if overlay.count():
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(400)
