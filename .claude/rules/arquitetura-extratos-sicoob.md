---
paths:
  - "extratos_sicoob/**"
---

# Arquitetura: extratos_sicoob/

> Trecho da seção "Arquitetura", movido do `CLAUDE.md` em 21/09/2026 sem mudar uma palavra.
> Carrega sozinho quando o Claude lê um arquivo dos caminhos acima.
> Mudou o código? Atualize AQUI — este é o lugar deste texto agora.

- `extratos_sicoob/` — aba Extratos Sicoob: cria a árvore do fechamento
  mensal e baixa OFX + PDF de cada conta do SicoobNet Empresarial.
  **Único módulo com navegador PRÓPRIO** (executor de 1 worker e perfil
  `.chrome_profile_sicoob`): é outro site e outro login, então pendurar na
  thread do Anexar só acoplaria. Os módulos têm prefixo `sicoob_` porque nome
  de módulo é global no sys.path — um `config.py` aqui sequestraria o
  `import config` do Anexar. **O login é manual, por decisão de projeto**: a
  tela do Sicoob tem reCAPTCHA, e nada aqui tenta contorná-lo; o robô espera
  a lista de contas aparecer e assume dali. O mapa conta→pasta vive em
  `contas_sicoob.json` FORA do repo (número de conta e razão social), como o
  `pix_reembolso.json`. Armadilhas resolvidas: (1) **o botão "PDF" é
  inutilizável** — chama `window.print()` e abre o preview do Chrome, que é
  MODAL, trava o navegador e não fecha nem por `Target.closeTarget`;
  diferente do ERP, trocar `window.print` NÃO adianta (o site guarda a
  referência antes), e imprimir a SPA sai com a tela do IB e o painel
  sobreposto. O PDF vem do formato **HTML**, que é download comum, aberto numa
  aba e convertido por `Page.printToPDF`; (2) o formato de
  exportação só marca clicando no `span.checkmark` do `ib-sicoob-input-radio`
  — no texto ou no card não dá erro e não marca nada, e a falha só apareceria
  no passo seguinte, por isso conferimos o botão antes de clicar; (3) o painel
  é um drawer com `div.overlay.visivel` que intercepta TODO clique, inclusive
  o "Trocar conta" — fechá-lo é obrigatório entre contas, e clicar no próprio
  overlay resolve; (4) no datepicker os dias do mês são `<a>` e os vizinhos em
  cinza são `<span>` em `td.ui-datepicker-other-month`, então mirar
  `td:not(.ui-datepicker-other-month) > a` acerta elemento e mês de uma vez;
  há `select` de mês e ano (mês 0-indexed), dispensando as setas. Antes de
  arquivar, o OFX é conferido contra `ACCTID` e período — o pior erro possível
  é o extrato de uma empresa cair na pasta de outra, e nada no disco denuncia.
- **O Chrome do Sicoob abre SEMPRE em pt-BR** (`locale="pt-BR"` e
  `--lang=pt-BR` no `SicoobClient`), 05/10/2026. O Sicoob reconhece o "PC
  cadastrado" — e aceita UM por usuário — por um retrato que a página monta
  antes de criptografar: a extensão (CPU, memória, discos fixos, telas), WebGL,
  `navigator.language`, resolução e núcleos. O perfil do app estava com o
  idioma das páginas vazio, o Chrome caiu em pt-PT e o banco passou a pedir o
  cadastro do PC. Provado ao vivo mudando só o idioma: `POST
  /api/dispositivo-usuario/identificar` respondeu 3 (desconhecido) com pt-PT e
  2 (reconhecido) com pt-BR. Para diagnosticar de novo: o retrato aparece
  interceptando `JSON.stringify` na página, antes da cifra. Guardado por
  `tests/test_sicoob_idioma.py`. NUNCA abrir este perfil fora do
  `SicoobClient` — só como o app abre.
- **O Chrome do Sicoob é Chrome de verdade, conectado por CDP** (07/12/2026,
  depois da Cloudflare). Aberto pelo `launch_persistent_context` do
  Playwright, a página de login carregava mas as chamadas internas
  (`/sicoobnet/api/parametros`, `/usuario`, `/public/api/app/config`) levavam
  403 `cf-mitigated: challenge` e o banco mostrava "Ocorreu um erro ao
  executar a operação". Hoje `abrir_chrome` roda o chrome.exe no perfil
  (`argumentos_chrome`: porta de depuração em 127.0.0.1, `--lang`/
  `--accept-lang` pt-BR, nada de `--enable-automation`/`--no-sandbox`/
  `--disable-extensions`) e o cliente conecta por `connect_over_cdp`. **A
  porta é escolhida por nós (`porta_livre`)**: com `--remote-debugging-port=0`
  o Chrome 158 se marca `navigator.webdriver` = true e a Cloudflare recusa de
  novo — medido, só isso mudando. O idioma, que era o `locale` do Playwright,
  agora é `fixar_idioma_do_perfil` (o perfil do app guardava
  `intl.accept_languages` = pt-PT) e, antes de qualquer ida ao banco, o
  cliente confere `navigator.language` = pt-BR (`IdiomaErrado`) e
  `navigator.webdriver` = false (`ChromeNaoAbriu`); falhou, fecha o Chrome e
  nada vai ao Sicoob. Fechar é por `Browser.close` (o Chrome grava cookies e o
  `cf_clearance`); `terminate` só depois de `PRAZO_FECHAR`. Janela do Sicoob
  já aberta = o chrome.exe sai na hora e vira `ChromeNaoAbriu` com recado.
  Download (`expect_download`/`save_as`) e `Page.printToPDF` provados pelo
  CDP em perfil temporário. `headless=True` ainda usa o Playwright (ninguém
  chama assim). Guardado por `tests/test_sicoob_idioma.py`.
- **A verificação da Cloudflare na frente do Sicoob**, 07/12/2026. O banco
  passou a responder `403` com `Cf-Mitigated: challenge` e a página
  "Verificando se você é humano"; no Chrome do app a 1ª passagem levou ~2 min
  e o perfil ficou com `cf_clearance` (vale 1 ano, mas o banco pode pedir de
  novo). `SicoobClient.esperar_cloudflare` reconhece a página pelo título
  ("Um momento..."/"Just a moment...") ou pelo `#challenge-error-text`/
  `#challenge-form`/`#challenge-stage` — NUNCA pelo script
  `/cdn-cgi/challenge-platform/`, que a Cloudflare põe também nas páginas
  normais —, avisa a pessoa e espera (`TEMPO_CLOUDFLARE`, 5 min; no login o
  `TEMPO_LOGIN`). Roda depois do `goto` do login, da seleção e do extrato e
  no começo do `_conferir_sessao`. Não passou no prazo = `DesafioCloudflare`,
  subclasse de `SessaoPerdida`, para quem já para a fila por sessão caída
  parar igual. Nada clica na caixa nem disfarça o robô. Para
  diagnosticar sem abrir o banco: copiar `Default/Network/Cookies` do perfil e
  listar os `cf_*` com a data. Guardado por `tests/test_sicoob_cloudflare.py`.
- **O aviso do banco (SweetAlert2, `.swal2-container`) cobre o ⇄**, 20/10/2026.
  A 1ª "Conferir agendamentos" pelo app parou antes da 1ª conta: Home às
  17:01:59, Chrome fechado às 17:02:44 — os 45 s da espera pela lista; as seis
  contas saíram "não foi lida". Os scripts da prova de 15/10 fechavam o aviso
  à mão; o app não. Hoje `_abrir_selecao` chama `_fechar_aviso` antes do
  clique — só com OK/FECHAR/ENTENDI quando é o único botão, senão Esc; botão que confirma ("Sim",
  "Assinar") nunca é clicado —, e `ir_para_selecao`, se a lista não abrir,
  confere a sessão, recarrega e tenta UMA vez mais (o cabeçalho com o ⇄
  também some depois de várias trocas). A conta que fica sem ler leva o
  porquê para a tabela (`agendamentos_sicoob.motivo_da_parada`). Guardado
  por `tests/test_sicoob_aviso.py`.
- **`saldo.py` lê o saldo de cada conta do Sicoob** (entrega 4, "Pagamentos
  do dia"), só leitura e par de `pendencias.py`: entra na conta pelo ⇄
  (`acessar_conta`), confere a conta no cabeçalho da tela e só então pede, com
  o mesmo `fetch` da página logada. **Endereço medido em 22/10/2026** com o
  dono logado e os saldos conferidos na tela: `GET /api/home/obter-informacoes-
  widget-movimentacoes-inicio` (o do quadro de movimentações da Home), sem
  conta no endereço nem no pedido — a resposta é da conta SELECIONADA. A
  página chama com `?block-ui=...` e o fetch do app não leva (provado sem ele). O saldo é `contaCorrente.extratoContaCorrente.resumo.
  saldoEmContaCorrente` com o sinal em `naturezaSaldoRes` (C/D; outro valor
  é recusado); `erroServicoMovimentoContaCorrente` true vira "não lido"; e a
  conta da resposta (`cabecalho.numContaCorrente`, número JSON) é conferida
  de novo contra a pedida: o número traz TODOS os dígitos com o DV
  (conferido ao vivo), e a igualdade é exata, ignorando só zeros à esquerda;
  sem número, recusa. A prova ao vivo do coordenador (22/10, só leitura) deu
  HTTP 200 nas 3 contas, sem `block-ui`. Tudo num bloco de constantes; `ROTA_SALDO = ""` desliga a
  leitura. Se a prova ao vivo der 401/403 com a sessão viva, a contingência
  está na docstring (voltar a "" e escutar a resposta da Home, num plano à
  parte). O bloco de constantes é o ÚNICO lugar do endereço e dos campos.
  **Falhas**: sessão caída e endereço mudado (`EnderecoMudou`: 404/405/410,
  resposta que não é JSON) PARAM a fila e marcam as contas que faltavam com o
  porquê; formato estranho numa conta (`FormatoDaConta`) deixa só ela "não
  lida", e duas seguidas param a fila. Nenhuma conta some e nenhuma vira
  R$ 0,00. Quem chama é `tela_do_dia/sicoob_na_tela.py`, numa thread própria
  (o `SicoobClient` nasce e morre nela). Guardado por
  `tests/test_sicoob_saldo.py`.
  **A conta casa pelos DÍGITOS** (prova ao vivo 22/10/2026): o
  `acessar_conta` procura a linha da lista pelo TEXTO, e o cadastro com
  "12345-6" não achava "12.345-6". `entrar` pega o número como o
  `listar_contas()` o escreve (`como_na_lista`) e passa ESSE; sem achar, tenta
  como veio. A falha da conta que o login não enxerga é a constante
  `pendencias.FORA_DESTE_LOGIN` (a mesma frase de `saldo.FORA_DESTE_LOGIN`):
  é por ela que o "Conferir agendamentos" da tela do dia oferece o outro
  acesso. `pendencias.py` e `baixar_comprovantes` ainda passam o número do
  cadastro direto.
- **Prova de saldos (27/10/2026)**: `saldo.ler_contas` e
  `saldo.ler_em_dois_acessos` aceitam `ao_ler(page, numero)`, chamado só
  depois de uma leitura OK, com a conta ainda aberta; exceção dele vai ao
  `log` e não desfaz a leitura. Quem usa é `tela_do_dia/prova_sicoob.py`
  (print da Home). E `baixar_comprovantes/inter_saldo.py` lê o saldo ATUAL de
  uma conta Inter no perfil dela (`inter_baixar.pasta_do_perfil`): espera o
  QR (`esperar_login`), OUVE `GET cdpj-api…/cc/saldo/v3/` (`disponivel`) ou
  repete o pedido de dentro da página, confere número E nome da empresa no
  CABEÇALHO da tela (`texto_do_cabecalho` → `conferir_conta`) antes de usar o
  valor, e fotografa. **Nunca a tela inteira (04/12/2026)**: sem o número no
  ERP, a razão social esperada como contraparte de um Pix na lista conferia a
  conta de OUTRA empresa, e o saldo e o print dela foram gravados trocados.
  Cabeçalho ilegível (sem "Saldo", número e nome logo abaixo) = recusa; vale
  para o saldo, o Autenticar, o OFX (`inter_ofx`) e o Baixar comprovantes
  (`inter_baixar.conferir_empresa_aberta`, pela razão social, antes do 1º PDF).
  **Extrato completo como segunda fonte (29/10/2026)**:
  uma conta PJ só mostra o saldo no extrato; sem saldo ou sem número na tela
  inicial, a leitura abre `URL_EXTRATO_COMPLETO`, ouve a resposta do BFF
  (`ROTA_EXTRATO_COMPLETO`), lê `balance.data.balances[DIGITAL_ACCOUNT].
  available` (`saldo_do_extrato`, `LidoInter.via` = "extrato") e confere a
  conta pelo cabeçalho daquela tela. O gancho `extra(page, autorizacao, extrato)`
  roda na MESMA sessão depois da conta conferida (o "Autenticar no banco"
  lista ali Pix, 2ª via e extrato); falha dele vai a `extra_erro` e não perde
  o saldo. Correções da revisão final (27/10): SEM o número no
  ERP, só a razão social INTEIRA (o nome do cabeçalho, normalizado) confere
  — nome curto não; a conta é conferida ANTES do print (`_ler_na_pagina`;
  conta errada = sem print); `esperar_login(..., parar=)` corta a espera do
  QR (padrão: nunca, o Baixar comprovantes não muda); `SELETOR_MOSTRAR_SALDO`
  (Sicoob em `prova_sicoob`, Inter em `inter_saldo`) é o gancho do "olho"
  do saldo mascarado — vazio = não clica, medir ao vivo.
  **Menos idas de página (26/11/2026)**: o login é confirmado na própria
  tela inicial (`esperar_entrar`: sem marca de login e com o número da conta
  ou os três cabeçalhos da sessão; sem nada disso `FOLGA_SEM_SESSAO` s depois
  de sair do login, cai no `esperar_login` de antes); a tela inicial não é
  recarregada (o `escutar_saldo` deixa de fora o 401/403 de antes do QR); a
  conta cujo saldo veio do extrato na última leitura vai direto a ele
  (`ler_via`/`gravar_via`, `<perfil>.via.txt` ao lado do perfil) e, sem
  saldo ou sem conferir ali, volta à tela inicial — outra conta aberta para
  como sempre; `TEMPO_SALDO` 30 → 12 s antes do pedido de dentro da página;
  tela parada até `TEMPO_TELA_PARADA` (10 s) olhando a cada 0,5 s. O tempo
  de cada passo vai ao Registro ("tempos: Chrome … · QR … · saldo … · print
  … · total …", `Cronometro`). Nada disso foi medido ao vivo ainda.

## Login lento não derruba a leitura (10/12/2026)

A Prova de saldos de 10/12/2026 deu "Timeout 45000ms exceeded" nas 24 contas
do Sicoob sem pedir o login: o `goto` da tela de login esperava o evento
`load` com o prazo padrão de 45 s. `SicoobClient._abrir_login` abre com
`domcontentloaded` e `TEMPO_ABRIR_LOGIN` (90 s); estourou com o Chrome já no
Sicoob, segue para o `wait_for_selector` do login (10 min); nem saiu da aba
em branco, tenta mais uma vez e para com `ChromeNaoAbriu` ("O site do Sicoob
não abriu…"), nunca com o "Timeout" cru. Testes: `tests/test_sicoob_login_lento.py`.
