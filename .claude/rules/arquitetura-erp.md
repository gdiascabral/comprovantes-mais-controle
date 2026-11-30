---
paths:
  - "erp/**"
  - "conciliacao/erp/**"
  - "anexar/mc_api.py"
  - "aportes/mc_catalogos.py"
  - "pagamentos_dia/baixa_erp.py"
  - "nuvem/contas_novas.py"
  - "ferramentas/sonda.py"
  - "docs/ERP-CLIENTES.md"
  - "tests/test_erp*.py"
---

# Arquitetura: erp/ (falar com o Mais Controle)

> Trecho da seção "Arquitetura", movido do `CLAUDE.md` em 21/09/2026 sem mudar uma palavra.
> Carrega sozinho quando o Claude lê um arquivo dos caminhos acima.
> Mudou o código? Atualize AQUI — este é o lugar deste texto agora.

- `erp/` — um lugar só para falar com o Mais Controle, com **a regra dos dois
  tokens escrita UMA vez**. Oito lugares do app tinham redescoberto por conta
  própria qual token pedir, quais cabeçalhos copiar e qual `user-agent` passa
  pelo WAF, e o conhecimento se contradizia POR ESCRITO — um arquivo dizia "o
  token é o `jwtToken`, NÃO o `accessToken`" e outro dizia o contrário, os dois
  certos para back-ends diferentes, e nenhum dizendo isso inteiro. O inventário
  que levantou tudo, com `arquivo:linha` para cada afirmação, é
  `docs/ERP-CLIENTES.md` (PR #22); o pacote é o PR #24. Três módulos, uma frase
  cada: `hosts.py` é ONDE (só endereços, não fala com ninguém — as mesmas
  quatro URLs estavam escritas em sete arquivos), `sessao.py` é QUEM (o login,
  os dois tokens, os cabeçalhos por host, o `user-agent` e o transporte HTTP
  direto) e `pagina.py` é COMO, quando é pelo navegador (o
  `page.evaluate(fetch)` que estava duplicado em `anexar/mc_api.py` e
  `aportes/mc_catalogos.py`, com espaçamento diferente).
  **A regra, em `sessao.token_para`**: o login é UM só
  (`POST {legacy}/users/login`) e devolve DOIS tokens — `jwtToken` (~348 chars,
  JWT, vale 24 h) é o do `prod-erp-api`; `accessToken` (27 chars, nem é JWT,
  vive SEGUNDOS) é o do `legacy-api`. Trocar um pelo outro devolve 401, e vale
  igual para o token capturado do navegador: foi assim que o token da
  telemetria acabou usado contra o `prod-erp-api`. Os cabeçalhos também são
  conjuntos diferentes (`cabecalhos_para`), e **só o legado manda `user-id`** —
  sem ele o ERP recusa o lançamento com "não achei o usuário responsável", que
  não aponta para lugar nenhum.
  **O 401 do legado é rotina; o do `prod-erp-api` é notícia.** No legado o
  token venceu entre uma chamada e a seguinte, então `Sessao.pedir` relogia
  **uma vez** e repete — e **só em GET**, ou em PUT/POST que o CHAMADOR marcar
  com `idempotente=True`, porque um POST que criou lançamento e perdeu a
  resposta duplica o que criou (ver "Aporte não se repete"). O padrão é o
  seguro: esquecer a marca custa uma exceção, pôr a marca onde não cabe custa
  uma segunda baixa. No `prod-erp-api` um token de 24 h recusado é sessão
  derrubada de verdade — o ERP aceita UMA sessão por usuário, e relogar ali
  seria tomá-la de volta, em silêncio, de quem estiver com ela; sobe
  `SessaoRecusada` e quem chamou decide. Quem separa os dois casos é
  `ErpErro.codigo`, o status HTTP, e **não o TEXTO da mensagem** — decidir por
  `str` quebra na primeira vez que alguém melhora a frase. Sessão nascida de
  `de_login` fica sem a credencial em memória e por isso não relogia: ninguém
  relogia em nome de quem não entregou a senha.
  **A migração é uma aba por PR, e três já entraram.**
  `conciliacao/erp/api.py` virou casca sobre `erp.Sessao` (PR #31) — mesma
  classe, mesmo construtor, mesmos retornos e as mesmas exceções, e por isso
  `nuvem/contas_novas.py` e `ferramentas/sonda.py`, que emprestam o `SessaoApi`,
  migraram de graça, sem serem tocados; o laço de 3 tentativas escrito à mão
  saiu, porque falando por `requests` o `Retry` vem pronto.
  `pagamentos_dia/baixa_erp.py` (PR #33) foi o mais barato porque **nunca soube
  se havia navegador**: exige do transporte só `_buscar`/`postar` e lê
  `{"__erro": status}`, que é exatamente o que `erp.TransportePagina` expõe — e
  a baixa dele **não é marcável como idempotente**, porque o `POST .../paids`
  CRIA um pagamento. `conciliacao/erp/payments.py` (08/09/2026) ganhou o par
  `payments_api.py`, que lê a lista pela mesma `SessaoApi` dos saldos — o
  token sai do host da URL, então um login serve aos dois back-ends. Faltam os
  consumidores 4, 6, 7 e 8 da ordem escrita no fim do
  `docs/ERP-CLIENTES.md`, e **`anexar/mc_api.py` é o último de propósito**: é
  ele que tira o token do cabeçalho da página logada e monta a consulta
  reaproveitando a URL que a TELA mandou, e dele dependem Anexar, Conferência,
  Pagamentos do Dia e Contratos — migrar isso é trocar a fundação com a casa em
  cima. Enquanto ele não migra os dois convivem, o que é aceitável: o `erp/`
  nasce sabendo a regra dos tokens, e ele nasceu adivinhando-a.
  **Login por fora derruba METADE da sessão do Chrome, e isso tem cara própria**
  (06/10/2026). O `POST /users/login` feito por HTTP (o do próprio app na
  abertura, no "⟳ Atualizar contas", na coleta dos saldos) cancela o
  `accessToken` do legacy-api que o Chrome do app está usando, mas o `jwtToken`
  do `prod-erp-api` continua valendo. A página parece logada, o que lê do
  `prod-erp-api` funciona, e só o legado toma 401. Nos Aportes isso trazia
  contas e participantes e parava nas categorias; a leitura pela metade ficava
  guardada e o "Lançar" acusava "Nada parecido no cadastro" para cadastros que
  existiam. Remédio em `aportes/aportes_frame._preparar_sessao`: leitura só é
  guardada inteira; 401 do legado (ou captura que não acontece, porque a página
  recarregada cai no login) leva a UM `garantir_login` e UMA releitura; e a
  captura começa sem o token velho. Provado ao vivo forçando um login por fora
  entre a captura e a leitura (`tests/test_aportes_cadastro_401.py`).

- **O Chrome central e o porteiro** (14/10/2026; manual em `docs/PORTEIRO.md`).
  O ERP aceita uma sessão por usuário, mas abas do MESMO perfil do Chrome
  dividem a sessão. Então um Chrome por acesso, com CDP só em 127.0.0.1, e os
  robôs abrem aba nele em vez de logar. Três módulos:
  `central.py` sabe ONDE está cada acesso (`acessos.json` na pasta central,
  lido com BOM ou sem; formato errado vira `ValueError` com o caminho) e COMO
  subir o Chrome uma vez (`garantir_chrome`, sob trava de arquivo, apagando o
  `History` do perfil antes do `popen`, porque o Chrome 152 cai no 1º download
  de perfil que já baixou). Não importa nada do app: o água e energia o copia
  byte a byte em `coletor/mc_central.py` — mudou aqui, copie lá.
  `sessao_pagina.py` é a `SessaoPelaPagina`, o que `Sessao.logar` devolve com
  o central ligado: uma aba própria numa thread própria, que copia a
  autenticação do tráfego da tela e faz `fetch` de dentro da página; uma por
  (processo, acesso), guardada em `sessao._CENTRAIS` e fechada no `atexit`.
  **E toda sessão se fecha sozinha no fim do programa** (03/11/2026,
  `_fechar_no_fim`, por `threading._register_atexit`): script que a pedia
  direto à classe e terminava sem `fechar()` deixava a aba no Chrome central
  (9 sobrando, RAM subindo), e `atexit` comum chega tarde — a aba ficava.
  Referência fraca, para não segurar sessão que já sumiu.
  `esquecer_central(nome, sessao)` descarta a guardada (fecha a aba, quieto)
  SÓ se ela `is` a sessão que falhou — a recriada por outra aba não cai —,
  para o próximo `logar` montar outra — a tela do dia usa depois de um erro do ERP
  (a guardada pode estar `viva` com a autenticação de antes de um login).
  `porteiro.py` (no servidor) entra pela tela: sobe o Chrome, confere o login
  a cada ciclo e fecha a própria aba ao sair (Ctrl+C, SIGTERM/SIGBREAK,
  `atexit`). **Entre os ciclos ele dorme PULSANDO** (`porteiro._dormir`, passos
  de `PASSO_RESPIRO` = 0,5 s chamando `MCClient.pulsar`), e não com
  `time.sleep(intervalo)`: medido no servidor em 29/10/2026, com o sono inteiro
  a aba nova que um robô abria no Chrome central só pedia a página no instante
  do ciclo seguinte do porteiro (até 2 min depois) — o robô de bases do
  PORTAL-MORAIS desistia nos 20 s dele. O Playwright sync do porteiro só trata
  o que chega do navegador durante uma chamada.
  **Regra: robô nunca fecha o Chrome central** — nem `browser.close()` nem
  `ctx.close()`; com `connect_over_cdp` isso derruba os outros e a sessão.
  Cada um fecha só as abas que abriu (`AbaCentral`).
  **Chrome central TRAVADO (09/11/2026)**: às 14:04 ele parou com a porta 9230
  ABERTA e calada (janela "não respondendo"). `chrome_vivo` dava False, e cada
  `garantir_chrome` abria OUTRO chrome.exe no perfil, preso para sempre no aviso
  "o Chrome não está respondendo". O porteiro ficou preso numa chamada do
  Playwright (`new_cdp_session` do `ids_das_abas`, sem prazo) até 14:33.
  Agora: `central.estado_chrome` → "vivo"/"fechado"/"mudo" (porta aceita, nem
  `PRAZO_LENTO` de 10 s responde); **só "fechado" sobe Chrome**, "mudo" levanta
  `ChromeTravado` (RuntimeError, texto com "não responde na porta" — passageira
  no `rodar_e_relatar.py`). O porteiro conta ciclos mudos (`Socorro`) e no
  `LIMITE_MUDO`º (3, ~6 min) chama `central.matar_chrome` — **a única exceção à
  regra acima, e só o porteiro a usa**. A `Guarda` (linha à parte, só HTTP e
  processos) solta o porteiro preso: ciclo parado >5 min com Chrome mudo → mata
  o Chrome; >15 min com Chrome vivo → mata o driver do Playwright; >20 min → sai
  (código 3). A cada ciclo o porteiro grava `porteiro-vivo.json`, e
  `python -m erp.vigia` (tarefa "MoraisEng - Vigia do porteiro", 5 em 5 min)
  levanta o porteiro parado/preso e manda UM e-mail "PORTEIRO FORA" após 10 min
  fora e UM "PORTEIRO VOLTOU". `ids_das_abas` pergunta o targetId uma vez por aba.
  **Todo `connect_over_cdp` no central passa por `central.conectar`**
  (09/11/2026). Em 04/11 e 09/11 ele estourou 180 s e a pessoa lia
  `Timeout 180000ms exceeded`; em 09/11 uma sonda alvo por alvo achou UMA aba
  do ERP calada no `Runtime.enable` (as outras, inclusive omnibox e jam.dev,
  respondiam) e, minutos depois, tudo voltou e conectou em 0,9 s. Agora o
  prazo é `PRAZO_CONEXAO` (45 s), e no estouro `sondar_alvos` abre uma sessão
  por alvo pelo websocket do NAVEGADOR (`Target.attachToTarget` com
  `flatten`, `Runtime.enable` com `PRAZO_ALVO` de 3 s, `detachFromTarget`;
  teto `PRAZO_SONDA` de 20 s) e `ChromeSemResposta` traz o recado: qual aba
  não responde (título e só o HOST, nunca o caminho), "se for sua, feche; se
  for de robô, espere e tente de novo", e "não feche o Chrome inteiro". A
  sonda **só pergunta**: nunca fecha, recarrega nem navega aba (pode ser de
  outro robô ou da pessoa; quem fecha é gente). O websocket é `_CanalCdp`, só
  biblioteca padrão e só 127.0.0.1 — o `websockets` não está no exe.
  `ChromeSemResposta` é `RuntimeError` e NÃO `TimeoutError`: `except
  TimeoutError` no app quer dizer trava de arquivo ("outro robô está
  entrando"). Os três que conectam — `AbaCentral`, `MCClient._entrar_no_central`
  e `login_principal._AbaPrincipal` — mandam `relatorio()` (aba por aba, com
  ms) ao diagnóstico; o login principal e a `SessaoPelaPagina` entregam o
  recado inteiro como `ErpErro` (o ramo genérico do login cortava em 160
  caracteres). Testes: `tests/test_erp_central_sonda.py`, com um Chrome falso
  num socket local de porta sorteada; o conftest
  (`_sonda_nunca_no_chrome_de_verdade`) falha o teste que tentar sondar porta
  9200-9299. Mudou o `central.py`: copiar no `coletor/mc_central.py` do água e
  energia (lá a cópia já estava atrás desde o `pid_vivo`).
  **A trava de login é comum ao app e ao água e energia**:
  `<perfil>/../.<nome>.login.trava`, pela mesma `central.trava`; quem precisa
  logar no central espera quem já está logando.
  **O LOGIN PRINCIPAL** (28/10/2026, decisão do dono; `login_principal.py` +
  `login_tela.py`). diagnostico.log de 22 a 28/10: "o Chrome central
  'principal' não está logado no ERP — o porteiro precisa entrar" em TODA
  abertura (a conferência de contas novas desistia calada) e no "Buscar
  pagamentos e saldos". No notebook não há porteiro, e a `SessaoPelaPagina`
  nunca entrava: nascia em `#/login` em CORRIDA com o login da aba do Anexar e
  esperava 90 s. Agora há UM caminho de login, sempre primeiro:
  `login_principal.garantir_logado(acesso, caiu=False, log=) -> bool` (True =
  entrou agora). **A decisão "fora" é tomada na MESMA rota do MCClient e da
  leitura** (`#/payable-installments`, recarregada) e **só com sinal FORTE**
  (`login_tela.SINAIS_FORTES`: campo de senha, "Entre na sua conta");
  "não tem permissão" sozinho NUNCA dispara login — o ERP o mostra também
  com sessão boa (revisão de 28/10/2026; a leitura usa o mesmo critério).
  Logado (porteiro de pé no servidor, ou outra aba já entrou): ninguém loga.
  Fora: UMA aba própria entra pela tela com o login guardado e termina PARADA
  em `#/app/dashboard` — só desconecta, não fecha. A aba nasce por `PUT
  /json/new` (não vem para a frente, ao contrário do `new_page()`), o
  targetId dela fica em `<perfil>/../.<nome>.login.aba` e ela é achada de
  novo pelo targetId via CDP (`Target.getTargetInfo`), nunca rodando JS nas
  abas dos outros. Os outros pedidos esperam: no processo, uma
  `threading.Lock` por acesso (com prazo, `PRAZO_TRAVA_PROCESSO` → `ErpErro`
  "outro pedido de login…"); entre processos, a trava de arquivo
  `.<nome>.login.trava` (espera `ESPERA_TRAVA` 180 s, `velha` =
  `login_tela.VELHA_TRAVA` 600 s), relendo a tela depois de pegá-la (o
  outro pode ter acabado de entrar). **`central.trava` recupera na hora a
  trava de pid MORTO** (`central.pid_vivo`: no Windows por `OpenProcess` +
  `GetExitCodeProcess`, NUNCA `os.kill`, que lá mata o processo); arquivo
  sem pid legível só pela `velha` — por isso a espera de 180 s abaixo da
  `velha` de 600 s é coerente: trava viva é alguém entrando de verdade.
  Mudou o `central.py`: copiar no `coletor/mc_central.py` do água e energia.
  Verificação recente (`VALIDADE`, 30 s) vale para quem não viu a queda;
  `caiu=True` só a aceita se for POSTERIOR ao pedido — três pedidos "caiu"
  juntos fazem UM relogin. **Login que falha fica em carência**
  (`CARENCIA_FALHA`, 60 s): todo pedido nesse intervalo recebe o mesmo
  `ErpErro` sem tentar de novo. Roda numa thread própria, com Playwright
  próprio (quem pede já tem o seu, e sync só serve na thread que o criou),
  e quem pede espera no máximo `PRAZO_TOTAL` (trava + login + folga).
  **`_sessao_do_central` pede o principal FORA de `_TRAVA_CENTRAIS`** e
  passa a resposta a `do_acesso(ja_pedido=)`: o login de minutos não prende
  quem só quer a sessão já aberta. `_esperar_pronto` tem teto fixo
  (`_TETO_PRONTO`, 120 s) e, estourado, fecha a aba SEM esperar a dona;
  `fechar` espera no máximo `_PRAZO_SAIDA` (o `atexit` nunca pendura).
  `login_tela.py` é o caminho do MCClient num lugar só: `SINAIS_DE_LOGIN`,
  `JS_LOGIN_ANGULAR` + `entrar_pelo_controller` (scope do AngularJS),
  `credencial_do_acesso` (a do `acessos.json`, senão o `login.dat` do app;
  nunca impressa) e `caminho_da_trava`; `MCClient._login_pelo_controller` e
  `_credencial` delegam para ele. Sem login guardado o erro diz "entre no ERP
  pelo app uma vez (Minha aba no ERP) para guardar o login". **Os três
  consumidores**: `SessaoPelaPagina.do_acesso` pede o principal ANTES de abrir
  a aba (a leitura nunca navega antes dele); caindo mesmo assim em `#/login`
  (queda no meio, 401, `relogar`), recarrega a rota de captura a cada
  `_RECARGA_NO_LOGIN` (5 s) — pega o login de outra aba — e só depois de
  `_SO_RECARGA` (15 s) pede o principal com `caiu=True`; NUNCA entra sozinha.
  Tela que não mostra nem área logada nem login dá erro dizendo isso (o recado
  do porteiro saiu). `reentrou()` avisa uma vez que o principal entrou por ela:
  a tela do dia põe no Registro "a sessão do ERP tinha caído; entrei de novo e
  li os saldos" SÓ com relogin de fato; a 2ª tentativa que passa sem relogin
  diz "li os saldos na 2ª tentativa" (o erro cru vai ao diagnóstico). O `MCClient` central pede o
  principal, confere a própria aba (`_conferir_sessao`, com reload), e vendo
  a queda pede `caiu=True` antes de cair no login próprio de sempre (sob a
  trava; fica como último recurso, que deixa a pessoa entrar na janela). A
  abertura (contas novas) passa por `SessaoApi.logar` → `Sessao.logar` →
  `SessaoPelaPagina` e ganha o mesmo caminho; o recado da desistência é o
  motivo real. **O porteiro não muda**: abre o `MCClient` com
  `login_principal = False`, porque ele É quem entra. Testes:
  `tests/test_erp_sessao_pagina_login.py` (dublês; o conftest proíbe a aba
  real do principal, `_login_principal_nunca_abre_chrome`, por `pytest.fail`
  — que o `except Exception` do MCClient não engole — e cobra de novo no fim
  do teste; um teste com o
  `garantir_chrome` trocado por 127.0.0.1:9230 encontrou o Chrome central do
  dono vivo nessa porta).
  **`MC_CENTRAL=off`** desliga tudo e o app volta a ser o de antes; renomear o
  `acessos.json` para `acessos.json.off` faz o mesmo na máquina inteira.
  Arquivo de acessos com problema falha FECHADO (`ErpErro`/`RuntimeError`),
  nunca cai no login HTTP — que derrubaria a sessão central.

- **A fila e a segunda tentativa do `conectar`, e o `erp/cdp_cru.py`**
  (18/11/2026). O app falhou a tarde toda no notebook ("não respondeu em 45 s
  para o robô conectar", "Target closed", HTML das PF sem sair) com scripts de
  outros chats abrindo abas no mesmo Chrome (31 cópias de um `cdp.py` em
  `ferramentas/`, nenhuma na faxina). **Medido num Chrome de teste**: UMA aba
  com a página presa (JavaScript em laço, ou um `alert`) faz todo
  `connect_over_cdp` estourar, porque o Playwright manda `Runtime.enable` a
  cada aba e espera todas; rede lenta e robô conectado parado NÃO fazem isso.
  Três defesas, nenhuma fecha aba viva de ninguém:
  (1) **a fila** `central.fila(acesso)` = trava `.<acesso>.conectar.trava` ao
  lado do perfil (`ESPERA_FILA` 210 s, acima do pior caso de um `conectar`, ~190 s;
  `VELHA_FILA` 300 s; pid morto sai na hora), segurada só durante o connect e durante a abertura e o carregamento
  de uma aba por CDP cru. `conectar(..., acesso=)` entra nela, e os três que
  conectam (`AbaCentral`, `MCClient._entrar_no_central`,
  `login_principal._AbaPrincipal`) passam o acesso; sem acesso, não há fila.
  Fila que não anda é `TimeoutError`, que no app já quer dizer "outro robô
  está entrando". (2) **a segunda tentativa**: no estouro, se a sonda vê todas
  respondendo, tenta de novo na hora; se vê aba calada, pergunta de
  `PASSO_VOLTA` (5 s) em `PASSO_VOLTA` até `ESPERA_VOLTA` (60 s) e, voltando,
  tenta de novo UMA vez. Sonda que falha, ou aba que não volta, dá o recado de
  sempre, com a sonda mais nova. Prova ao vivo (Chrome de teste, aba presa
  20 s, prazo 8 s): o primeiro connect estourou e o segundo entrou, 15,4 s no
  total. (3) **a faxina dos mortos fora do porteiro**: `faxina.limpar_mortos`
  é uma passada só com a regra 1 (aba REGISTRADA de pid morto); o
  `MCClient` a roda antes de conectar e o `cdp_cru` antes de abrir — no
  notebook não há porteiro para isso. **`erp/cdp_cru.py`** é o CDP cru
  oficial dos scripts de `ferramentas/` (a mesma cara de `pedir`,
  `cabecalhos_para` e `fechar`): `SessaoCdp()` abre a aba em `about:blank`
  dentro da fila, registra na faxina, navega a PRÓPRIA aba para capturar os
  cabeçalhos (nunca `Page.reload` na aba de ninguém), faz `fetch` de dentro
  dela (401 em GET recaptura uma vez; POST nunca repete, e escrita sem
  resposta sobe `ResultadoIncerto`: pode ter gravado, conferir antes de
  repetir). A aba do login principal também nasce e carrega na fila
  (`central.esperar_carregar`) e fecha só a dela
  no `with`, no `fechar()` ou no fim do programa. Só biblioteca padrão
  (`_CanalCdp`, que ganhou `enviar`/`proxima` para ler eventos). O conftest
  põe a fila numa pasta temporária, troca `limpar_mortos` por nada e encolhe
  a espera. Testes: `tests/test_erp_fila_e_segunda_tentativa.py`.
  **Mudou o `central.py`: copiar no `coletor/mc_central.py` do água e
  energia** (pendente desde esta mudança).

- **A aba que a própria leitura abriu e que congelou é fechada por fora**
  (30/11/2026). Na Prova de saldos das 11h54 a 1ª leitura dos saldos
  (`SessaoPelaPagina`) desistiu de uma aba própria que travou carregando
  ("about:blank", muda no `Runtime.enable`) e a deixou aberta, porque a thread
  dona estava presa numa chamada a ela; o `connect_over_cdp` da 2ª tentativa
  esperou por essa aba, a sonda a apontou, ela não voltou em 60 s, e as 30
  contas saíram "não lidas". Agora `AbaCentral.nova_aba` guarda o `targetId`
  de cada aba que ELA abriu, `AbaCentral.fechar_por_fora()` a fecha pelo
  `GET /json/close/<id>` (só 127.0.0.1, de qualquer thread, sem Playwright —
  `central.fechar_alvo`), e `SessaoPelaPagina._esperar_pronto`, ao desistir
  com a dona ainda presa, chama isso antes do `fechar(esperar=False)`. Não
  contradiz "a sonda só pergunta": a sonda continua sem fechar nada, e aqui
  quem fecha é a dona da aba, só a dela. Testes em
  `tests/test_erp_sessao_pagina.py` e `tests/test_erp_central_sonda.py`.
  Mudou o `central.py`: copiar no `coletor/mc_central.py` do água e energia.
