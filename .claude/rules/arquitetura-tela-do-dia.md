---
paths:
  - "tela_do_dia/**"
  - "pagamentos_dia/leitura_do_dia.py"
  - "tests/test_tela_do_dia*.py"
  - "tests/test_leitura_do_dia.py"
---

# Arquitetura: tela_do_dia/ (aba "Pagamentos do dia")

> Carrega sozinho quando o Claude lê um arquivo dos caminhos acima.
> Mudou o código? Atualize AQUI.

A aba nova do grupo DIÁRIO (entrega 1 da especificação de 21/10/2026, passos 1
a 4): saldos, o que vai sair, os aportes e o Excel do dia numa tela só. As
abas "Remessa/Retorno" e "Saldo de pagamentos" continuam no menu, sem mudança,
até esta estar provada. O papel `aprovador` NÃO a vê (`nuvem/usuarios.py`,
`ABAS_DO_PAPEL`).

**Nada desta aba escreve no Mais Controle.** O único caminho até o ERP é a aba
Aportes: as operações entram na lista "A lançar" dela e o dono confere e clica
"Lançar no Mais Controle" lá.

## Quem decide o quê

Toda regra mora num módulo puro, com teste sem janela; `frame.py` é a tela
fina (lê o ERP na thread do navegador, mostra, pergunta, grava o dia). A
máquina do dono não roda teste de tela sem liberação, então **regra nova vai
para um módulo puro, nunca para o frame** — a tela só tem a guarda por AST de
`tests/test_abas_em_paralelo.py` (`avisar_se_ocupado(aba=)` = `submeter(dona=)`).

| Módulo | Decide |
|---|---|
| `valores.py` | dinheiro digitado e mostrado; o float da Remessa vira Decimal na entrada (`de_float`); "1500.50" ambíguo é recusado pela régua de `aportes.regras` |
| `saldos.py` | passo 1: sistema × banco por conta; o ajuste guarda o original e acusa quando o ERP mudou depois dele; saldo do dia = banco (digitado, senão lido do Sicoob), senão sistema; `nota_banco` diz por que o Sicoob não foi lido e `banco_mudou` acusa o lido que mudou depois do ajuste |
| `saldo_sicoob.py` | passo 1: qual conta do Sicoob é cada linha (`agendamentos_sicoob.conta_sicoob`, o caminho da Remessa), o lido, a hora, o recado de falha, o JSON `DD MM - saldos do sicoob.json` |
| `sicoob_na_tela.py` | o "Reler Sicoob" e a frase da hora: thread própria daemon, fila, botão pela regra dos botões da tela |
| `agendamentos_na_tela.py` | o "Conferir agendamentos" do cartão 5: qual é o HTML do dia, as recusas, a thread própria e a pergunta do outro acesso; o motor é o da Remessa (`pagamentos_dia/conferir_agendamentos.py`) |
| `prova_saldos.py` | Prova de saldos: quais contas Sicoob/Inter do painel entram (Sicoob por `saldo_sicoob.contas_do_painel`; Inter por `contas_mc` × `contas_inter.json`, só empresa com UM login); Caixa pelo CNPJ da empresa (`contas_mc` × `contas_sicoob.json`), sem conta de APLICAÇÃO e sem duas linhas no mesmo CNPJ, ✅/❌/⚠ em centavos, células e nomes de arquivo |
| `prova_pdf.py` | o PDF da prova com o Pillow do exe: resumo paginado (18 linhas) + página(s) por conta com os dois prints empilhados a 1:1 |
| `prova_erp.py` | saldo atual do ERP (o caminho do Buscar) + print do cabeçalho com a linha da conta na grade `#/accounts`, numa aba do robô fechada no fim |
| `prova_sicoob.py` | saldo do Sicoob com print pelo gancho `ao_ler` de `extratos_sicoob.saldo` |
| `saldo_caixa.py` | saldo da Caixa (26/11/2026): um login do Gerenciador CAIXA vê as contas das empresas; abre a entrada das EMPRESAS (`/empresa/`) e clica no «Acessar o gerenciador», que leva ao login com `state`/`nonce` novos (o endereço do login copiado vale uma vez só; sem o botão, vai ao login sem eles); ouve `listarContas` (conta × CNPJ) e o resumo do Painel, e de dentro da página troca de conta como o menu (`selecionaConta`) para ler o "Saldo atual" de cada uma (`consultaTodosSaldos` com o `Authorization` que a página manda), voltando à conta original; compara SÓ a conta (a aplicação automática é outra conta no ERP) e o quadro com a aplicação vira nota no PDF; nunca digita endereço depois do login (derruba a sessão); CNPJ sem conta, com duas, número do ERP que não bate ou valor sem dois centavos = ⚠ |
| `saldos_para_o_dia.py` | o saldo da Prova de saldos vale para esta aba (dono, 16/11/2026): o Sicoob entra no `saldos do sicoob.json` do dia (lido troca, falha não apaga lido bom, Prova sem nenhuma conta lida não grava) o Inter no `saldos do inter.json` e a Caixa no `saldos da caixa.json` (30/11/2026, mesmo formato, chave = CNPJ); `BancosDoDia` põe o último saldo lido HOJE do Inter e da Caixa na coluna BANCO, **sem prazo** (dono, 30/11/2026: "todas as contas usam o último saldo bancário lido do dia, nunca o do ERP"; a trava de 120 min de 16/11 caiu) e só com o mesmo número de conta, senão a linha fica "banco não lido" dizendo qual conta foi lida |
| `prova_na_tela.py` | o botão "📸 Prova de saldos": recusas, ERP na vaga do Anexar, bancos na thread `prova-saldos`, Parar, PDF e pasta |
| `pagamentos.py` | passo 2: por linha do painel, o que VAI SAIR, o JÁ ENVIADO (soma no a pagar) e o que está BLOQUEADO; conta sem linha no painel vai para `fora`, com o motivo, em vez de sumir |
| `aportes.py` | passo 3: mínimo, sugestão da aba Regras, conta-mãe primeiro com alerta forte, movimentos «À MÃO» no M (entra) e no E (sai) |
| `para_aportes.py` | os aportes definidos viram `Operacao` da aba Aportes, com pendências (não foram) e avisos (foram, confira) |
| `aporte_dos_socios.py` | o aporte de fora na conta-mãe dividido entre os sócios (quem são, a divisão inicial, a validação, as operações com chave `defora:`) e o aviso de igualar do Controle de aportes |
| `autenticar.py` | "Autenticar no banco": casa cada agendado pendente com o que o banco lista (mesma conta, código de barras, depois valor + descrição colada, favorecido só desempata, grupo ambíguo não prova, pendência de assinatura derruba, dividido só com todas as partes); os conversores dos itens do Sicoob e do Inter |
| `autenticar_sicoob.py` | a leitura do Sicoob do Autenticar: contas com pendente, conta aberta conferida, comprovantes EFETIVADOS mês a mês, Pix enviados, pendências; HTML do comprovante só dos de mesmo valor; outro acesso |
| `autenticar_na_tela.py` | o botão do cartão "Agendados a confirmar": recusas, thread `sicoob-autenticar`, pergunta do outro acesso |
| `excel_do_dia.py` | passo 4: o MODELO.xlsx com os números da tela |
| `erp_do_dia.py` | os saldos do ERP, sempre pelo Chrome do app. Aba nova que não abre: pede pela aba dos pagamentos (04/12/2026). `ler_e_guardar` deixa a lista de contas do dia (sem saldo) em `contas_do_dia.json`; com ela, e algum banco lido hoje (Prova), o Buscar de HOJE que não consegue os saldos abre o dia com o sistema vazio e o saldo do banco (dono, 04/12/2026). Os pagamentos lidos ficam na memória por 30 min (`decisoes.LeituraGuardada`) e a próxima busca do mesmo período pergunta se continua |
| `dia_de_trabalho.py` | o JSON do dia |
| `decisoes.py` | o que a tela faria com `if`: "—" de conta sem saldo, movimento à mão válido, quando o Excel e os geradores recusam, quais operações seguram |
| `conferencia.py` | passo 2 editável: eventos da nuvem → decisão por alvo (`dobrar`); liberar, desmarcar, editar, desfazer, remover à mão; validações (motivo, forma de pagar, reembolso, à mão); o "tem certeza?" (`pede_certeza`); o aviso de casamento do Anexar |
| `geracao.py` | o `Resultado` que planilha, HTML e remessa leem: o da Remessa + liberados, editados e à mão (status LIBERADO / EDITADO / À MÃO); `para_a_remessa` tira o à mão |
| `lancamento_do_erp.py` | o link do lançamento (só leitura, pelo Chrome do app): fornecedor, CC, NF, OC, conta, valor em aberto, se já está pago |
| `agendados.py` | passo 6 e "a confirmar": a foto de cada pagamento, a situação (o que se prova e o que espera resposta), quando reler, validação da resposta |
| `lista_diretor.py` | passo 7: nome curto por conta, ordinais, ordem de ontem como sugestão, o texto do WhatsApp |
| `nuvem_do_dia.py` | a leitura orquestrada: nuvem + releitura do ERP + retorno do banco, sem tela (dublês nos testes) |
| `passo2.py` | regras puras do passo 2: que botão vale em cada linha, edição, a pergunta ao gerar com a nuvem em erro, gravar-e-reler |
| `passo67.py` | regras puras de "Agendados a confirmar", "Marcar agendados" e "Lista do diretor": marcas, confirmação do "Pago", `reler_tudo` |
| `janelas.py` | os diálogos finos (motivo, edição, à mão, resposta, nome curto); a regra que valida mora nos módulos acima |
| `pf_na_tela.py` | a aba PF: contas PF e Moura Dantas marcáveis (cache `contas_pf.json`), período, caixa dos reembolsos, «Ler e gerar o HTML» na vaga desta aba; a regra é `pagamentos_dia/html_pf.py`; cartão 4 «Dar baixa pelo arquivo», regra em `pagamentos_dia/baixa_pelo_arquivo.py` |

## Abas PJ e PF (12/11/2026)

Pedido do dono: a tela abre com duas abas no alto, **PJ** (a tela de sempre) e
**PF e Moura Dantas** (`pf_na_tela.AbaPF`). Trocar mostra outro meio
(`AreaRolavel` própria) e esconde o Buscar/Reler do cabeçalho; o Registro e a
barra de andamento (a doca) são os mesmos, e o Parar também (`_parar`).

- **Contas**: TODAS as contas cujo nome tem PESSOA FISICA ou MOURA DANTAS
  (`html_pf.contas_da_aba`, por palavra inteira, sem acento), lidas do ERP a
  cada geração (`erp_do_dia.ler_saldos`, o caminho do Buscar) e guardadas em
  `contas_pf.json` ao lado do exe com as marcadas. A primeira geração (sem
  cache) lê todas.
  **«Buscar contas»** (dono, 13/11/2026) lê só a lista, e o Buscar das PJ a
  repassa (`AbaPF.receber_contas` no `_receber_leitura`); conta nova chega
  marcada, a que sumiu sai, as outras ficam como o dono deixou
  (`pf_na_tela.marcadas_depois`).
- **Leitura**: a MESMA do Buscar (`leitura_do_dia.ler_pagamentos`) com
  `contas_escolhidas` — que entram mesmo sendo "APENAS LANÇAMENTO" (o
  `CONTAS_IGNORAR` das PJ não vale aqui; `montar_registros(contas_escolhidas=)`).
  Sem anexo, R$ 1,00, `so_com_reembolso`, boleto em imagem: tudo igual às PJ.
  **Conta fora da lista entra, com alerta** (dono, 17/12/2026): a lista de
  contas do ERP esconde a conta em que o usuário do app está em "usuários
  bloqueados", e a de contas a pagar mostra os títulos dela — duas Sanesc de
  uma conta Moura Dantas assim sumiram do HTML sem aviso. A tela passa
  `contas_conhecidas` (todas as contas da aba, marcadas ou não); título A
  PAGAR de conta PESSOA FISICA / MOURA DANTAS fora delas entra
  (`leitura_do_dia.contas_fora_da_lista`), com aviso no Registro e o alerta
  `html_pf.ALERTA_FORA_DA_LISTA` na linha (vira "Olhe"); a conta aparece em
  "Contas lidas" com "(fora da lista)". A desmarcada pelo dono continua fora,
  e a que o app já conhecia (`contas_pf.json` lido ANTES de ser regravado) e
  sumiu da lista também: é desativada. Revisão de dinheiro do mesmo dia: o
  título da conta fora cujo detalhe não voltou (o ERP pode recusar o
  `/overview` de conta bloqueada, e `listar_overviews` descarta calado) é NÃO
  LIDO — sem o detalhe some o "PAGAR PARA"; o alerta manda dar a baixa à mão
  (a conta não está no seletor do «Já paguei»).
  **E passa a morar na lista** (dono, 18/12/2026: "coloca a conta junto com
  as outras"): a conta que entrou fora da lista é guardada no
  `contas_pf.json` com `bloqueada: True`, marcada, e cada lista nova do ERP a
  mantém (`pf_na_tela.adotar_bloqueadas`; só conta da aba — as particulares
  dos sócios, também bloqueadas, nunca). Dali em diante entra como as outras,
  sem o alerta; `ler_pagamentos(contas_bloqueadas=)` mantém o título dela sem
  detalhe como NÃO LIDO. Sem id, não serve de conta do «Já paguei», e a
  linha leva `html_pf.ALERTA_CONTA_BLOQUEADA` (baixa à mão, na conta certa —
  revisão de dinheiro: sem ele o seletor vinha com a conta da baixa
  anterior). As marcas somam a conta adotada às de AGORA, na thread da
  interface (o dono pode mexer nelas durante a leitura). Se o ERP voltar a
  mostrá-la, vale a do ERP; limite conhecido: se depois a esconder de novo,
  ela já é "conhecida" e some como conta desativada, igual ao PR #224.
  Testes: `tests/test_pf_conta_fora_da_lista.py`,
  `tests/test_pf_conta_bloqueada_na_lista.py`.
- **Saem direto** (`regras_pf.json` ao lado do exe — nomes de gente e de obra,
  fora do repositório): pedaço do centro de custo (`cc_fora`) ou de quem recebe
  (`favorecidos_fora`); e todo cartão ou link. Vão para "Não entraram" com o
  motivo, junto com os omitidos da apuração.
- **Reembolso dos sócios**: as linhas deles vão SEMPRE no HTML (dono,
  24/11/2026: "pra não precisar gerar 2 HTML"). No topo da página, o botão
  «Reembolsos para <confirmar_antes> na lista» os põe na lista (na ordem em
  que estariam, `data-ordem`) ou na seção RECOLHIDA, e refaz no navegador os
  totais, a lista por conta e a numeração. A caixa do cartão 2 só diz como o
  HTML ABRE; a escolha feita no botão fica no navegador só para AQUELA
  geração (`pagamentos_pf:reemb:<arquivo>:<hora da geração>`): recarregar
  mantém, gerar de novo abre como a caixa manda (revisão de dinheiro). O «já paguei» é pela chave da linha,
  então mover o cartão não mexe na marca, e a lista das baixas leva todo
  cartão marcado, esteja onde estiver. Testes:
  `tests/test_html_pf.py::test_reembolso_vai_sempre_no_html_e_a_caixa_so_diz_como_abre`.
- **HTML** `pagamentos_pf_<de>_a_<até>.html`: código de barras (ITF) e o QR do
  boleto; Pix pelo copia-e-cola que veio pronto ou QR montado pela chave com a
  descrição das PJ dentro (`html_pf.descricao_do_pix`); mesmo código em dois
  lançamentos alerta nos dois. «Já paguei» pede a conta: a do pagamento
  anterior vem preenchida, a troca vale dali em diante, e o primeiro do dia é
  escolhido (guardado por dia no navegador). «Baixar lista das baixas» gera o
  JSON (lançamento, título, valor, conta, data) da etapa 3 (abaixo).
- **Revisão de dinheiro (13/11/2026)**: (1) a marca é por LINHA
  (`html_pf.chave_da_marca`, "<id>#<linha>" no dividido), e o JSON leva
  `lancamento_id` e `parte` à parte; (2) parcial, valor que diverge, alterado
  na leitura, pagar à mão e já pago não têm código (`bloqueio_duro`); as
  outras ATENÇÕES (`_motivo_do_bloqueio` das PJ) escondem o código atrás de
  "Conferi o alerta — mostrar o código"; (3) o tipo da chave sai de
  `regras.tipo_de_chave_pix` sobre o `paidToBankAccount` (o declarado), CPF e
  CNPJ só com DV fechando, ambíguo sem QR; (4) as marcas ficam numa chave só
  do navegador (`pagamentos_pf`), então o pago num HTML aparece pago no do dia
  seguinte; (5) "MESMO CÓDIGO" olha linhas comuns e reembolsos recolhidos
  juntos; (6) o "Conferir agendamentos" da Remessa não sugere
  `pagamentos_pf_*.html`.
- Nada escreve no ERP, **exceto o cartão 4** (abaixo).

## Dar baixa pelo arquivo (etapa 3, 18/11/2026)

O JSON do «Baixar lista das baixas» volta ao app pelo cartão 4 da aba PF
(«Escolher o arquivo de baixas…»). A regra é `pagamentos_dia/baixa_pelo_arquivo.py`
(pura, `tests/test_baixa_pelo_arquivo.py`); a tela só escolhe o arquivo, chama
na vaga desta aba e mostra a conferência.

- **Só pelo Chrome central** (porteiro, `erp_do_dia._logar_pela_pagina`): com o
  central desligado o botão recusa antes de abrir qualquer coisa. Nunca login HTTP.
- **Conferência antes de tudo**, uma linha por item, vermelho não baixa: título
  em aberto e sem pagamento; valor em aberto (`remainingValue`, senão
  `pendingValue`) igual ao do arquivo ao centavo; conta com o mesmo id e o
  mesmo nome entre as ativas; não baixado antes pelo app; não repetido no
  arquivo; sem `parte` (dividido nunca é automático); data válida, não futura,
  até `DIAS_PARA_TRAS` (45) dias e não antes da abertura da conta. "Sem
  pagamento" inclui `sumOfPaidValues > 0` (pago em parte vale a conta
  cadastrada, não a do HTML).
- **O 200 não prova a baixa**: depois do POST o título é relido e só é ok com
  pagamento e nada em aberto; aceito e não fechado = "confira no ERP (não
  baixo de novo)", com o registro "ok" para nunca repetir. Registro que não
  grava depois do POST só avisa (fica "em_andamento") e a rodada segue.
- O registro é desta máquina: entre máquinas, quem segura é a releitura do
  título antes do POST.
- **A baixa não se repete**: relê o título logo antes do POST; o registro
  `baixas_pelo_arquivo.json` (ao lado do exe) anota "em_andamento" ANTES do
  POST e "ok" depois; um POST só. Erro no POST → relê: pagou = ok; não pagou =
  falhou, sem nova tentativa, registro limpo; não releu = INCERTO e a rodada
  para. "em_andamento" sem baixa no ERP fica vermelho na próxima carga
  ("confira no ERP"). Registro estragado levanta (nada é conferido).
- O corpo é o `default-paid` com `account` {id, name, openingBalanceDate} da
  conta do arquivo, `payingDate` e `value`/`paidValue` — o mesmo do
  `baixar.py` avulso que baixou as PF de 13 a 18/11/2026.

## "Vai sair" = entra e nasce marcada

Quem sabe o que vai sair é a apuração da Remessa, não esta aba: vai sair é a
linha que ENTRA na confirmação e nasce marcada
(`confirmacao.marcada_de_inicio` — o já enviado nasce desmarcado, o rejeitado
volta marcado). Bloqueado = não apto. Planilha, HTML e Remessa saem do
`confirmacao.remontar(entradas, ids_que_nao_saem)` — os mesmos que a janela da
Remessa desmarcaria sozinha.

**"Não gera de novo" não é "não sai da conta".** O já enviado em remessa viva
(ainda em aberto no ERP) fica em `ja_enviados`: fora de planilha, HTML e
remessa, mas SOMANDO no "a pagar" (coluna D do Painel, D do Excel e o aporte
mínimo), porque o banco ainda vai debitá-lo. A tela o mostra como "já enviado
(soma no a pagar)", separado dos bloqueados. Revisão final de 21/10/2026: fora
do a pagar, o mínimo saía baixo e a conta podia fechar negativa.

## Saldo do Sicoob (entrega 4, 22/10/2026)

A coluna BANCO das contas do Sicoob vem lida do SicoobNet, só leitura
(`extratos_sicoob/saldo.py`); no alto do passo 1, "Sicoob lido às HH:MM" e o
botão "Reler Sicoob" (`sicoob_na_tela.LeitorSicoob`). O frame só cria o
leitor no cartão 1 e o chama em quatro pontos: `_recalcular` (`aplicar`),
fim do `_receber_leitura` (`ler_se_faltar`), `_ligar_botoes`/`_limpar`
(`ligar`) e `fechar`.

- **O digitado vale sobre o lido.** A spec trata o saldo do banco como valor
  editável "inclusive para simular", com o original visível: o lido é o
  original, o digitado é o ajuste do dia (`banco_usado`). Se o Sicoob ler um
  valor DIFERENTE do que havia quando o ajuste foi feito, a linha fica em
  âmbar: "vale o digitado; o banco leu R$ X depois do seu ajuste".
- **O Buscar lê o Sicoob só sem leitura de hoje** (`ler_se_faltar`, ao fim do
  Buscar, quando já se sabe quais linhas são do Sicoob); com leitura do dia,
  vale a hora mostrada e o "Reler Sicoob" refaz.
- **Reler substitui a leitura inteira**: conta que falha fica "Sicoob não
  lido: motivo" com o banco VAZIO, nunca o valor velho calado nem R$ 0,00.
  A hora é a da conta lida há mais tempo; parcial diz "N de M contas".
- **Dois acessos do Sicoob** (prova ao vivo 22/10/2026: 19 lidas, 4 de
  OUTRO acesso, com outro QR Code). Sobrou conta "não aparece neste login"
  no fim da leitura: a tela pergunta (`askyesno`, padrão sim, pela fila —
  `_perguntar_outro_acesso`; a thread espera, e fechar o app responde não)
  "N contas são de outro acesso do Sicoob (…). Entrar com o outro acesso
  agora?". Sim: o Chrome do Sicoob do app (o MESMO perfil) fecha e abre de
  novo, espera o login do dono e lê SÓ as que faltaram
  (`saldo.ler_em_dois_acessos`). É o caminho já provado de
  `baixar_em_varios_logins`: o app não tem um "sair" do SicoobNet, e nada
  digita senha nem clica em aceite/2FA. As duas leituras viram UMA, cada
  conta com `acesso` (1 ou 2, guardado no JSON); a hora continua a da conta
  lida há mais tempo. Não: ficam "não lido", como antes. Segundo login que
  falha não perde o primeiro (as que faltavam levam o porquê); a que não está
  em nenhum dos dois diz isso. **Chrome que volta no MESMO acesso** (a
  sessão ficou no perfil; a lista de contas do 2º login é igual à do 1º, pelos
  dígitos): não lê de novo; as que faltavam ficam "não lido" com "o Chrome
  voltou no mesmo acesso do Sicoob: saia do SicoobNet (botão Sair) e clique em
  Reler Sicoob para entrar com o outro acesso" (`saldo.MESMO_ACESSO`). A
  lista de contas é lida UMA vez por login.
- **Outro banco fica digitado** (spec: "só Sicoob"). Duas linhas na mesma
  conta do Sicoob, ou linha que diz SICOOB e o cadastro não resolve, não são
  preenchidas e dizem por quê.
- **A leitura do dia é guardada** em `<RAIZ_SAIDA>/<ano>/<MÊS>/DD MM - saldos
  do sicoob.json`, arquivo PRÓPRIO (não disputa o dia de trabalho); de outro
  dia é ignorado, estragado vira aviso.
- **`ROTA_SALDO = ""` desliga tudo sem abrir o Chrome**: o rótulo diz
  "leitura ainda não ligada — digite o saldo do banco" e o Reler explica.
  Desde 22/10/2026 o endereço está medido e ligado.
- **Thread própria, nunca a do ERP**: o `SicoobClient` nasce e morre em
  `LeitorSicoob._t_ler` (`Thread` daemon, nome `sicoob-saldo`), e a tela só
  recebe pela fila. O perfil do banco é o da instalação, aberto só como o app
  abre.
- **Botão**: apagado sem leitura do ERP, lendo o ERP ou gravando na nuvem
  (`ligar(b.dia)`, a mesma regra de `passo2.botoes`) e enquanto lê o Sicoob;
  `reler` também recusa durante a gravação.
- **Um perfil do banco, uma sessão**: a leitura recusa com os Extratos ou o
  "Conferir agendamentos" da Remessa rodando (`outros_no_sicoob`, ligado no
  `comprovantes_app.py`), e o "Conferir agendamentos" passa a recusar
  enquanto esta aba lê, com o nome dela na mensagem
  (`LeitorSicoob.OCUPADO`). É a única mudança de comportamento da Remessa. A
  barra lateral mostra o ● em "dia" durante a leitura. O contrário também
  vale: "Baixar extratos" (Extratos Sicoob) e "Começar" (Baixar comprovantes,
  só quando há conta do Sicoob marcada) recusam enquanto esta aba lê, com o
  mesmo nome na mensagem — o `sicoob_ocupado` de cada uma é ligado no
  `comprovantes_app.py` e conferido antes de mexer em qualquer botão; sem ele
  (testes antigos), nada muda (`tests/test_sicoob_disputado.py`). Desde
  23/10/2026 o que as outras abas perguntam é `TelaDoDiaFrame.sicoob_ocupado()`
  — o saldo OU o "Conferir agendamentos" desta aba (ver abaixo); a barra
  lateral também.

## Conferir agendamentos (23/10/2026)

Pedido do dono: "já acrescente o de verificar os agendamentos no pagamentos
do dia". O cartão 5 ("Agendar (no banco)") tem o botão «🔎 Conferir
agendamentos», sempre aceso (não depende da leitura do ERP nem da nuvem: só
do HTML e do Sicoob) e apagado enquanto confere
(`agendamentos_na_tela.ConferenciaNaTela`). A Remessa/Retorno continua com o
dela, sem mudança de comportamento.

- **O HTML é o do dia DESTA tela, nunca escolhido num diálogo**:
  `<pasta base>/Pagamentos do dia/pagamentos_<período>.html`, o que o
  «HTML dos pagamentos» do passo 4 grava (`html_do_dia`). O período é o da
  leitura na tela; sem leitura (app recém-aberto), o dos campos DE/ATÉ pela
  regra do Buscar (`periodo_do_html`). Sem o arquivo, o botão diz "Gere o
  HTML do dia primeiro…" (`SEM_HTML`) e não abre nada. A pergunta antes de
  abrir o Chrome diz o nome do HTML e a hora em que foi gravado — HTML
  gerado antes de uma decisão do passo 2 é conferido como está; gere de novo.
- **O motor é o da Remessa** (`pagamentos_dia/conferir_agendamentos.py`):
  `separar` (as contas pelo caminho da remessa, as recusas "nenhuma do
  Sicoob" e "fora por cadastro"), `ler_no_banco` (toda conta nasce "não
  lida", contas do mesmo número juntas, só leitura) e `abrir_janela` (o
  resumão com a marca "Conferido" em `<html>.conferido.json`). Nada de regra
  de confronto nesta pasta (guarda em `tests/test_tela_do_dia_agendamentos.py`).
- **Outro acesso do Sicoob**: conta "não aparece neste login" faz a tela
  perguntar pela fila (padrão sim; fechar o app responde não) e o MESMO
  Chrome do app abre de novo para o outro acesso (QR Code), lendo só as que
  faltaram; volta no mesmo acesso → "saia do SicoobNet… e clique em Conferir
  agendamentos de novo" (`conferir_agendamentos.MESMO_ACESSO`); em nenhum dos
  dois, ou o 2º login que falha, deixa a conta VERMELHA com o porquê, sem
  perder as do 1º. Só esta aba passa `perguntar`; na Remessa a conta de outro
  acesso continua "não conferida".
- **Quem espera quem** (`comprovantes_app.py`): a conferência recusa com os
  Extratos, o Baixar comprovantes, o saldo do Sicoob DESTA aba ou o
  "Conferir agendamentos" da Remessa rodando
  (`agendamentos.outros_no_sicoob`); e o saldo desta aba, a Remessa, os
  Extratos e o Baixar comprovantes recusam enquanto ela roda, com
  "Pagamentos do dia — conferindo agendamentos" na mensagem
  (`agendamentos_na_tela.OCUPADO`). Thread daemon `sicoob-agendamentos-dia`,
  nunca a do ERP; `fechar` a interrompe.

## Prova de saldos (27/10/2026)

**Desde 29/10/2026 ela mora na aba Conciliação** (`conciliacao_dia/frame.py`,
ambiente "Provar saldos" — ver `arquitetura-conciliacao-dia.md`); aqui ficou
só o link «Prova de saldos → aba Conciliação» no cartão Saldos
(`ir_para_conciliacao`, ligado pelo app), e o `sicoob_ocupado` desta aba não
pergunta mais por ela. Os módulos `prova_*` continuam nesta pasta: o
hospedeiro precisa ter `anx`, `cfg`, `mapping`, `contas_erp`, `_log`,
`_abrir` e `_pasta_pagamentos`, e a Conciliação lê os três primeiros no seu
«Ler as contas do ERP». O texto abaixo descreve o botão; onde diz "esta aba"
ou "cartão Saldos", leia a aba Conciliação.

Botão "📸 Prova de saldos" (`prova_na_tela.ProvaNaTela`). Spec:
`docs/superpowers/specs/2026-10-27-prova-de-saldos-design.md`; plano:
`docs/superpowers/plans/2026-10-27-prova-de-saldos.md`.

- **Duas threads em paralelo**: o ERP vai para a vaga desta aba no Anexar
  (`anx.submeter(ROTULO_ERP, prova_erp.ler, ..., dona=tela)`, com
  `avisar_se_ocupado(aba=tela)` antes — o arquivo está em `_CHAMADORES` de
  `tests/test_abas_em_paralelo.py`); Sicoob e Inter vão na `Thread` daemon
  `prova-saldos`, que no fim espera o ERP (até `ESPERA_ERP`, em fatias que
  olham o Parar), monta as linhas e grava
  `Pagamentos do dia/Prova de saldos/Prova de saldos AAAA-MM-DD HHhMM.pdf`,
  com os prints em `Pagamentos do dia/Prova de saldos/prints/AAAA-MM-DD HHhMM/`.
  No fim o Explorer abre com o PDF selecionado (`explorer /select,`).
- **Inter junto com o Sicoob (26/11/2026)**: medido pelas horas dos prints
  das Provas de 18 a 25/11, o Inter esperava o Sicoob inteiro (~1,5 a 2,5
  min) e levava ~2 min nas 3 contas. Hoje o Inter roda na `Thread`
  `prova-inter`, que começa no 1º `progresso` do Sicoob (depois do login
  dele: antes, a janela do QR roubaria o foco de quem digita a senha); sem
  Sicoob, ou com ele falhando antes, começa na hora. `_ler_bancos` espera
  as duas. O rótulo junta as duas falas (`_mostrar`: "Sicoob … · Inter …";
  fase que não é de banco apaga a do Inter) e o Registro do Inter vai pela
  fila. Erro inesperado do Inter deixa as contas que faltavam "não lidas"
  com o porquê. Dentro de cada conta, menos idas de página e o tempo de
  cada passo no Registro (`inter_saldo`, ver `arquitetura-extratos-sicoob.md`).
- **Foco (exceção consciente à regra "nunca `new_page()` no meio de uma
  tarefa")**: a aba do robô no ERP vem para a frente; por isso ela abre
  PRIMEIRO — `prova_erp` avisa (`ao_abrir_aba`) e a thread dos bancos espera
  (`_esperar_aba_do_erp`, até `ESPERA_ABA_ERP`, ou ERP pronto, ou Parar)
  antes de abrir o Chrome do Sicoob ou do Inter.
- **Rótulo** muda a cada fase (lendo o ERP, Sicoob conta N de T, QR da X,
  Inter X lendo/lido/não lido, Esperando o ERP, Gerando o PDF); conta Inter
  não lida (QR vencido inclusive) vai na hora ao Registro como ⚠.
- **Parar**: corta a espera do QR do Inter e a do ERP (contas = "parado");
  o login do Sicoob é um `wait_for_selector` só — o rótulo manda fechar o
  Chrome dele.
- **Sicoob casa pela LINHA**: `contas_da_prova` usa a posição em
  `saldo_sicoob.contas_do_painel` (uma por linha, na ordem), nunca o
  rótulo; falha inteira do Sicoob usa `recado_da_falha(e, depois=...)`
  ("tente de novo a Prova de saldos").
- **Conta incerta não bate**: falha, outra conta aberta no Inter, valor que
  não chegou → ⚠ com o motivo; Parar → nenhum PDF. O print é só prova: o
  número nunca sai de imagem; print que falha vira "Sem print: <porquê>".
- **Trava**: a prova pergunta `outros_no_sicoob` (Extratos, Baixar
  comprovantes — inclusive só Inter —, Reler Sicoob, Conferir agendamentos
  das duas abas) antes de qualquer botão apagar; enquanto roda, entra no
  `sicoob_ocupado` desta aba (que Extratos, Remessa e Baixar consultam) e no
  `ComprovantesFrame.inter_ocupado` (Baixar com conta Inter marcada recusa).
- **ERP**: saldo pelo `erp_do_dia.ler_saldos` (nunca login HTTP); print do
  cabeçalho (`SEL_CABECALHO_GRADE`, a medir) unido à linha
  `.MuiDataGrid-row[data-id=<UUID>]` em `#/accounts` (`recorte` → `clip`; sem
  cabeçalho visível, só a linha), clicando só
  "Exibir valores" e "próxima página", numa aba do robô
  (`MCClient._nova_aba_do_robo`) fechada e retirada de `_minhas` no fim.
- **PDF**: cores RGB do próprio `prova_pdf` (papel, não tema); situação em
  palavra (BATE/NÃO BATE/NÃO LIDA), porque Arial/Segoe UI não têm ✅/❌.
  Legível no celular: print nunca ampliado e só reduzido ao que passa da
  `LARGURA_UTIL` (1634 px), ERP em cima e banco embaixo, bloco que não cabe
  continua na página seguinte; JPEG `quality=95`, `subsampling=0`. Sem
  FreeType no exe, cai na fonte de bitmap (`_escrever` troca o que não é
  latin-1). O `--autoteste` (motor.py) só importa: não gera PDF.

## Leitura: duplicação conhecida

`pagamentos_dia/leitura_do_dia.py` orquestra as MESMAS regras da Remessa
(`montar_registros`, `analisar_remessa`, `grupos_da_confirmacao`) sem
reescrever nenhuma, mas a sequência de busca (`anexos_a_ler`, `baixar_textos`,
`ler_pagamentos`) é cópia declarada de `PagamentosDiaFrame._t_buscar` /
`_anexos_a_ler` / `_baixar_textos` / `_t_apurar`. Ela se resolve quando o frame
da Remessa passar a chamar estas funções em vez das cópias dele — o frame
estava em uso por outro branch quando esta aba nasceu, e por isso a única
mudança nele foi `receber_apuracao`. Até lá, regra nova de leitura vai nos
DOIS lugares.

A tela passa à leitura os mesmos argumentos da Remessa
(`reembolso.carregar`, `regras_pagamento.carregar_fornecedores` e
`carregar_confirmar`, `_carregar_mapas`, `_historico`). **Leitura interrompida
não monta nada**: não há `por_conta`, nem Excel, nem passagem para a Remessa —
a tela pede para buscar de novo. Sem lançamentos no período (`entradas is
None`), o Excel pode sair (a pagar zero é verdade), mas planilha, HTML e
Remessa recusam.

**Campo de datas DE/ATÉ** (pedido do dono, 22/10/2026, revendo a decisão de
21/10 de não ter): no topo do cartão 1, `widgets.CampoData` como na
Remessa/Retorno, mais o botão "Hoje". Os campos nascem com
`sugerir_periodo(hoje)` (`decisoes.textos_sugeridos`) e o Buscar lê o que
está neles (`decisoes.periodo_da_busca`: invertido troca, data inválida
recusa com recado). **Os campos ainda com a sugestão que o APP pôs, de outro
dia** (app aberto de um dia para o outro), **viram a sugestão de hoje** —
ninguém escolheu ontem; a comparação é pelo TEXTO, e não por `trace` da
variável, porque o `CampoData` reescreve a mesma data ao perder o foco.
**O dia de trabalho é o ATÉ** (`periodo.fim`): o JSON do dia, a nuvem do
dia (liberações, agendados, lista do diretor), a data dos aportes e o Excel
são desse dia, e continuam coerentes com um período escolhido. **O Sicoob só
é lido quando o ATÉ é hoje** (`saldo_sicoob.recusa_pela_data`): o saldo
lido é o de AGORA, e gravá-lo no arquivo de outro dia seria mentir — com o
ATÉ noutro dia, o Reler recusa com o recado, o automático do Buscar só
escreve no Registro, a leitura já guardada daquele dia (se houver) continua
valendo, e o rótulo do período diz "dia de trabalho DD/MM (não é hoje: o
saldo do Sicoob não é lido — digite o do banco)" (`periodo_na_tela(p,
hoje)`). É a mesma regra que já cobria a virada da meia-noite.
**Revisão do pacote (22/10/2026): o saldo do ERP também é o de agora.** O
Buscar recusa mais de 92 dias para trás (31 até 23/12/2026) e mais de 31 à frente.
**ATÉ depois de hoje adianta boletos** (dono, 29/10/2026: "às vezes o
diretor pede para já adiantar os boletos que irão vencer nos próximos
dias"; substitui a recusa "não dá para buscar o futuro"). `decisoes.
busca_do_dia` devolve `(periodo, adiantar_ate)`: o período do DIA termina
hoje (DE no futuro vira hoje) e o dia de trabalho continua sendo hoje
(saldo, Sicoob, nuvem, aportes, Excel). A leitura lista de DE até
`adiantar_ate` e, logo depois da lista de anexos (antes de detalhe e
download), `leitura_do_dia.separar_adiantados` tira o que vence depois de
hoje e NÃO se paga por código de barras (`relatorio.tipo_de_pagamento` ≠
"Boleto": Pix, transferência, débito automático). Boleto, guia e conta de
consumo entram no dia como qualquer outro (a pagar, aporte mínimo, HTML,
remessa, agendados, lista do diretor) e levam na Obs "adiantado — vence
DD/MM" (`Entradas.adiantar_de` → `confirmacao.marcar_adiantados`, em toda
`remontar`). Os campos continuam mostrando o ATÉ escolhido; o Registro diz
o que foi adiantado e quantos ficaram de fora. **Revisão de dinheiro do
mesmo dia (PR #161)**: (1) o `montar_registros` troca boleto por Pix em
vários ramos (PAGAR PARA, NF/OC + chave, autorizado, chave da observação),
então DEPOIS de montar `confirmacao.so_codigo_de_barras` manda para NÃO
ENTRARAM o adiantado que não saiu "Boleto" (`MOTIVO_ADIANTADO_NAO_BOLETO`;
a guia paga pelo Pix do QR, com `linha_da_guia`, fica); o omitido adiantado
também leva a marca. (2) **Lançamento com agendado de OUTRO dia ainda
pendente** (sem resposta ou "reagendado") sai do dia
(`geracao.sem_ja_agendados`, DESMARCAR local como a caixa dos reembolsos,
motivo "já agendado em DD/MM…"; `so_pela_tela` recusa ação nele): o boleto
adiantado voltava no Buscar do dia em que vence e o HTML novo não sabia do
"já paguei". Para pagar de novo: "Não saiu…" no cartão 1. Desde
23/12/2026 o respondido "Pago" com o título ainda aberto no ERP TAMBÉM fica
preso (`agendados.pagos_sem_baixa`, pela SOMA dos pagos do título), até a
baixa entrar. (3) Os campos com ATÉ futuro escritos num dia não
valem no seguinte (`decisoes.campos_de_outro_dia`, `_campos_adiantados`):
o Buscar volta à sugestão de hoje. O rótulo do período diz "+ boletos
adiantados até DD/MM". Com o ATÉ antes do dia em que os saldos foram lidos
(`_lido_no_dia`), o Excel do dia e o "Mandar para a aba Aportes" perguntam
primeiro, padrão NÃO: "O saldo é o de agora, não o de DD/MM. Gerar (Mandar)
mesmo assim?" (`decisoes.pergunta_saldo_de_agora`), e o rótulo do período
diz que os saldos (sistema e Sicoob) são os de agora. Sem
calendário de feriados, a tela NÃO avisa nada sobre o dia anterior; no dia
seguinte a um feriado, o dono escolhe o período.


## Leitura e boletos somados (entrega 5)

A tela liga `Entradas.dividir_boletos`; a Remessa, lendo sozinha, não (teste
por AST). Para dividir, a leitura lê o título no ERP só das linhas "vários
boletos" (`titulos_a_dividir` → `ler_titulos_no_erp`, falha fechada, só GET) e
remonta uma segunda vez. O resultado que a Remessa recebe da tela vai por
`geracao.para_a_remessa(geracao.resultado_da_tela(...))`, com os liberados
preservados: a divisão acontece DEPOIS deles. Regras de dividir, `parte_linha`,
id do HTML e baixa: ver "Lançamento dividido em N boletos" abaixo e
`arquitetura-pagamentos-dia.md` (`boletos_somados.py`).

## Saldos pelo Chrome do app

Regra do dono (14/10/2026): nada de `POST /users/login` por HTTP, que derruba a
sessão do Chrome. Central ligado: a sessão do porteiro (`Sessao.logar("", "")`,
que, se o central sumiu no meio, levanta em vez de cair no login). Central
desligado: a MESMA aba do robô que leu os pagamentos (`mc_api._fetch_json`).
**Central: erro do ERP na 1ª leitura esquece a sessão guardada e lê UMA vez
de novo** (`erp.sessao.esquecer_central`; prova ao vivo 21 e 22/10/2026: com o
Chrome do app logando no ERP na mesma rodada, a `SessaoPelaPagina` guardada em
`_CENTRAIS` ficava com a autenticação velha e o dia não era lido). A 2ª falha
sobe com o motivo dela; erro que não é do ERP não tenta de novo. Só se
esquece a sessão que FALHOU (`SessaoApi._sessao`, ou `erro.sessao` do porteiro
sem token), por identidade: a que a Conciliação acabou de recriar fica.
Erro do ERP vira `ErpError`, nunca saldo zero; `acessos.json` estragado falha
FECHADO. **Registro (28/10/2026)**: quando o relogin resolve (o login
principal dentro da `SessaoPelaPagina`, `reentrou()`), a linha é
`erp_do_dia.RELOGIN` ("a sessão do ERP tinha caído; entrei de novo e li os
saldos"); a 2ª tentativa que passa SEM relogin de fato diz
`SEGUNDA_TENTATIVA` ("li os saldos na 2ª tentativa"). O erro cru da 1ª vai
ao diagnóstico (`diag=`), nunca ao Registro. Conta sem saldo mostra "—" no mínimo e no saldo final, com situação
"erro"; o Excel recusa quando `validacao.exigir_todos_os_saldos` está ligado
(saldo do banco digitado supre o do sistema) e pergunta quando não está.

## O JSON do dia

`<RAIZ_SAIDA>/<ano>/<MÊS>/DD MM - dia de trabalho.json`, ao lado do Excel do
dia. Guarda os ajustes de saldo, o valor por aportador, os movimentos à mão e o
que já foi mandado para a aba Aportes (chave `destino|aportador` → VALOR
mandado, em Decimal; a subconta de investidor é `subconta:<número>|<destino>`
com o total — ver abaixo). Arquivo ausente = dia vazio; ilegível ou de outra data
LEVANTA, e aí a tela não grava nada (sobrescrever apagaria o que a pessoa fez)
e **não manda nada para a aba Aportes** (sem o arquivo não se sabe o que já
foi mandado hoje). **Os ajustes de saldo, a simulação e `enviados_aportes` continuam aqui, no JSON, de propósito** (entrega 2, 22/10/2026): o ajuste é rascunho que vale só para o dia, não decide o que é pago nem vai a banco ou ERP, muda várias vezes por dia (seria UPDATE numa base que é só de acrescentar), já guarda o original e o `quando`, e já falha fechado. O que decide o que SAI da conta (liberação, edição, à mão, agendado, lista do diretor) vai para a nuvem — ver "Conferência editável" e as seções seguintes.

## Aporte não se repete

Item já mandado hoje vira pendência, mesmo com o valor corrigido (300 → 350
viraria 650 no ERP se a primeira já estiver lançada). **Nunca** gravar carimbo
de hora em `enviados_aportes` (o JSON passaria a falhar na leitura) e nunca
oferecer "mandar de novo" — corrige-se na aba Aportes. Conta sem saldo do
sistema: a tela pergunta antes e segura as operações se o dono disser não.
`marcar_enviados` marca por IDENTIDADE do objeto, só o que a aba Aportes
aceitou.

**O registro é gravado ANTES de entregar** (`para_aportes.enviados_apos`): a
tela anota todas as mandadas, grava o JSON e só então chama
`receber_operacoes`; as recusadas são desmarcadas e gravadas de novo. Se a
primeira gravação falhar, NADA vai (erro na tela); se a segunda falhar, o
arquivo fica com as recusadas como mandadas — o lado seguro. Nos dois casos a
sessão recusa novos envios (`_dia_bloqueado`) até o próximo Buscar. Antes, a
falha ao gravar depois de mandar era calada, e o próximo Buscar esquecia o
envio (aporte em dobro).

O já mandado que **não está mais na lista da aba Aportes** (app fechado,
"Limpar tudo", já lançado e retirado) muda de recado: "não está mais na aba
Aportes — já lançou? confira no ERP antes de digitar de novo"
(`para_aportes.ainda_na_aba`, por pagador, recebedor e data).
A data das operações é a do dia de trabalho (`periodo.fim`), nunca a do
relógio: tela aberta depois da meia-noite mandaria com outra data e anotaria
no arquivo de outro dia.

## Aporte de fora dividido entre os sócios e aviso de igualar (29/10/2026)

Spec: `docs/superpowers/specs/2026-10-29-aporte-dos-socios-e-autenticar-design.md`
(PR 1). Regra do dono: os sócios da conta-mãe aportam só nela (ou no outro
banco da mesma empresa), na mesma proporção; um dia um aporta mais ou
sozinho e o outro iguala depois.

- **Quais contas**: `contas_da_mae` = a mãe e os destinos para onde ela só
  TRANSFERE na aba Regras. Aporte de fora noutra conta continua como antes
  (não vai) e o Registro diz "lance na aba Aportes à mão".
- **Quem são os sócios**: os aportadores da conta-mãe no **Controle de
  aportes** (`socios_da_mae`, conta casada pela conta do ERP do cadastro da
  mãe), com o nome COMPLETO resolvido EXATO no cadastro da aba Aportes. Não
  é o `confirmar_antes.json`: ele só tem o começo do nome, e casar nome
  incompleto é proibido. Sem a apuração da mãe, o aporte de fora não vai e o
  Registro diz por quê.
- **A janela** (`janelas.pedir_divisao`) abre no "Mandar para a aba Aportes"
  quando há aporte de fora nessas contas ainda não mandado (`ja_mandado`, por
  destino): uma linha por destino (os de fora no mesmo destino somam), um
  campo por sócio, já na proporção do Controle (`divisao_inicial`, pela
  `dividir_por_peso` — a soma fecha no centavo). Soma que não bate deixa o
  "Mandar" recusar; parte zero não vira operação; **Cancelar = nada vai**, nem
  o resto do clique.
- **Cada parte > 0** vira "Aporte de Capital" sócio → conta (`_modo` do
  cadastro), com chave `defora:<sócio>|<destino>` no `enviados_aportes`; já
  mandada vira a pendência "já mandado" de sempre. Destino com alguma parte já
  mandada hoje não reabre a janela (um segundo aporte de fora no mesmo dia
  vai à mão pela aba Aportes).
- **Revisão de dinheiro (29/10/2026)**: (1) **cada destino é tudo ou nada**
  — uma parte que não pode ir segura as outras ("nada deste aporte vai, para
  não ficar pela metade"), porque com uma parte mandada o destino conta como
  "já mandado" e a outra nunca mais sairia; o recado de já mandado diz de
  QUEM (`socios_ja_mandados`); (2) **a aba Regras já MANDADA hoje** (chave
  `destino|aportador` em `enviados_aportes`) do mesmo sócio na mesma conta
  também segura o de fora — zerar a linha da Regras depois de mandá-la não
  pode reabrir a porta (`_par_na_regras`); (3) a janela avisa o que a aba
  Aportes já tem hoje para aquela conta (`ja_na_aba`): quem digitava o
  aporte de fora à mão antes desta versão não o lança duas vezes; (4)
  destino fora do painel não vai (`movimentos_de_fora(rotulos=)`), como a
  tela não o soma.
- **Mesmo sócio na mesma conta pela aba Regras** (não acontece hoje, mas
  somar calado lançaria o dobro se fossem o mesmo dinheiro): pendência dos
  DOIS lados (`operacoes` devolve os pares, que vão a
  `para_aportes.operacoes(pares_em_dobro=)`).
- **Aviso de igualar** (`avisos_de_igualar`): uma frase por aportador com
  `LinhaAportador.diferenca > 0` ("X precisa aportar R$ D para igualar Y em
  <conta>"), conta com erro e recebimento sem dono avisam. Fica na faixa
  `lbl_igualar` do cartão 3 e no Registro; a janela mostra só os da mãe.
- **O Controle roda depois do Buscar** (dono: "toda vez que rodar os pgtos
  do dia"): `_receber_leitura` → `_rodar_controle` →
  `ControleAportesFrame.atualizar_se_livre` (nunca o diálogo de navegador
  ocupado; vaga do Controle em uso = tenta de novo a cada 2 s, até
  `ESPERA_CONTROLE`). O resultado chega por `ControleAportesFrame.ouvintes`
  (`ligar_controle`, no `comprovantes_app.py`), também quando a leitura
  falha.

## Movimentos à mão, distribuição e investidores numa linha só (item A, 22/10/2026)

O cartão "Movimentos à mão" tem três botões: aporte que entra na mãe,
transferência entre contas e **distribuição de lucros** (conta do painel →
quem recebe, `dia.distribuicoes`, chave `distribuicoes` do JSON do dia).
**A lista "Para"** (`decisoes.socios_do_cadastro`, dono 23/10/2026: a SPE
distribui lucro para a empresa sócia, que é conta do PAINEL, e ela "não
apareceu") tem dois grupos, cada um em ordem alfabética: primeiro as
PESSOAS do cadastro da aba Aportes (sem conta no ERP, ou aportador da aba
Regras; sem cara de empresa), depois as EMPRESAS do cadastro e as contas do
painel, menos a própria origem (a lista muda quando a origem muda). A
"cara de empresa" (LTDA, SPE, HOLDING…) só ORDENA, não tira ninguém — o
filtro de 22/10 (commit e55fdb3) tirava justamente a empresa sócia. A conta
que está no painel E no cadastro aparece UMA vez, pelo rótulo do painel: é
ele que a tela e o SUMIF do Excel somam no destino. **Lista e envio casam
pela MESMA regra** (`para_aportes.casar_no_cadastro`, revisão de dinheiro de
23/10/2026): nome ou nome oficial exatos, senão a conta do ERP exata, senão
o número da conta como último recurso — um candidato só no critério que
achou alguém; dois é "ambíguo" e não desce para o seguinte. Só o casamento
por nome ou conta esconde o nome do cadastro: ambíguo (ex.: uma pessoa que
divide a conta do ERP com a conta do painel) ou só pelo número deixa os
nomes à vista. A subconta de investidor nunca entra, nem a conta (do painel
ou do cadastro) que é uma delas — pela função única
`para_aportes.numero_de_subconta_de_investidor`, que olha o número no
rótulo e na conta do ERP de quem ele casa no cadastro ("Empresa - Sicoob -
Subconta 30001-1" × "INVESTIDOR SUBCONTA 30001-1"; a empresa cuja conta do
ERP é a subconta dos investidores); a mesma função vira pendência no envio.
`nova_distribuicao` recusa a própria origem, troca a conta do painel escrita
com outra caixa pelo rótulo exato (o SUMIF ignora maiúsculas; a tela não) e
recusa o par que a aba Regras já define como Distribuição com valor ("essa
distribuição já vem da aba Regras (R$ X); ajuste lá" — à mão por cima seria
o dobro no painel e no envio; `para_aportes.distribuicao_da_regras`, que
compara o par pelo texto e pelos nomes RESOLVIDOS no cadastro,
`mesmo_par`). **O par nos dois lugares** (gravado antes, ou posto na aba
Regras depois) não é somado calado: o painel mostra o erro "Distribuição em
dobro: origem → destino está à mão e na aba Regras — remova uma"
(`montar_aportes`, no alto dos alertas). O Excel continua somando os dois,
como a tela; o aviso é para o dono tirar um.

A distribuição SAI da origem (`AporteDaConta.distribui`: soma no mínimo e
tira do saldo final); **para outra conta do painel ela também ENTRA no
destino** (`entra_a_mao`, como uma transferência), senão o painel fecharia
errado. Vai para a seção «À MÃO» do Excel DEPOIS dos movimentos (B origem,
C quem recebe, H valor: o E do Painel a soma; o M só acha linha quando quem
recebe é conta do painel — e aí a tela também soma) e conta no limite de 20
linhas. O HTML a mostra de → para como os outros movimentos. O "Mandar para
a aba Aportes" a leva como **Distribuição de Lucro**, com o modo do cadastro
(sócio sem conta → Só pagamento; as duas pontas com conta → Pagamento +
Recebimento). Cada ponta casa pelo `casar_no_cadastro`, e vira pendência
clara: ambígua ("mais de um no cadastro…", com os nomes), não achada,
subconta de investidor ("distribuição de lucros não vai para subconta de
investidor") ou que só bate pelo NÚMERO ("confira o cadastro: só o número
bate"); o par que já vem da aba Regras também (a mesma recusa da janela,
para o que já estava gravado) — mas o "já mandado" vem ANTES, para o recado
dizer o que aconteceu. **Ao contrário também**: linha da aba Regras de tipo
Distribuição cujo par já foi mandado À MÃO hoje (chave
`chave_da_distribuicao`, comparada por `mesmo_par`) vira pendência "já
mandado à mão hoje (R$ X) como distribuição de lucros". Pendências de
cadastro: origem SEM conta do
ERP (a distribuição sai dela, e "Só recebimento" lançaria só a entrada) e destino
que é conta do painel (`operacoes(contas_do_painel=)`) SEM conta do ERP no
cadastro (o dinheiro entra nela, e "Só pagamento" lançaria só a saída).
Destino conta do painel sem saldo do sistema ganha o aviso de sem saldo,
como a origem. O mesmo par no dia vira UMA operação somada, com chave
própria de "já mandado" (`para_aportes.chave_da_distribuicao`).

**Aportador composto na aba Regras** ("Fulano/Beltrano"): nunca se casa pelo
primeiro nome (há aportadores diferentes com o mesmo primeiro nome). Destino
que é subconta de investidor no cadastro (número no rótulo ou na conta do
cadastro) vira UMA operação "Aporte de Investidor" daquela subconta,
dividida pelo cadastro, com um aviso listando os investidores de lá — desde
que a quantidade de nomes bata. Senão é pendência que diz o que cadastrar
(Novo cadastro → Subconta de investidor, ou um aportador por linha na aba
Regras com o nome completo). Só vale para regra de tipo **aporte**: composto
com outro tipo é pendência (A5). **O já mandado da subconta é pelo NÚMERO**
(`para_aportes.chave_da_subconta`, revisão de dinheiro de 22/10/2026, A4),
na linha composta e nas linhas por investidor, que são a mesma operação: a
mandada por uma porta segura a outra, com qualquer rótulo de destino. As
chaves antigas do JSON do dia (`destino|Fulano/Beltrano` e
`destino|<investidor>` cujo destino é a subconta) continuam lidas como já
mandado (`_ja_da_subconta`). **Transferência da aba Regras** não vai para a
aba Aportes e não é pendência: `Envio.informativos`, "transferência entre
contas: lance no banco; não é aporte", no Registro sem o "[!]" — também
com destino em subconta (o tipo é olhado antes da subconta).

O HTML dos pagamentos leva TODOS os movimentos definidos do dia que não são
pagamento de conta: desde 03/12/2026, como pagamento da conta que manda ou
pedido de aporte, com a chave do `pix_contas.json` (`decisoes.movimentos_do_dia`
→ `html_pagamentos.gravar(movimentos=)`; ver `arquitetura-pagamentos-dia.md`):
os aportes, transferências e distribuições da aba Regras (`definidos_validos`,
os mesmos do painel e do Excel, tipo pela regra — revisão geral de
22/10/2026, achado 1: a transferência e o composto do print ficavam fora) e
os à mão válidos, sem repetir: à mão com o mesmo de, para e valor de uma
linha da Regras sai (o "de fora" repete a regra cujo aportador não é conta
do painel). As seções ficam logo depois do quadro-resumo, com uma linha
no resumo que leva até ela (dono, 23/10/2026).

**A tela não pula ao editar** (dono, 28/10/2026: "sempre que adiciono um
valor ele volta a tela pro meio, abre de novo todas as seleções"). As
edições do dono (saldo, aporte, sugestões, movimento à mão, distribuição,
remover, gravação na nuvem, caixa de reembolso) chamam
`_recalcular_no_lugar`, que guarda a rolagem da `AreaRolavel`
(`self._corpo.canvas`) e a devolve num `after_idle`; `_encher_aportes`
mantém fechada a conta que o dono fechou (pelo texto da linha; na
primeira vez, todas abertas) e a linha do aportador editada selecionada,
como `_encher_pagamentos` e `_encher_saldos` já faziam.

## Excel do dia: zero, e não vazio

Escreve C (saldo do dia), D (a pagar), J/K, E4, H do Painel (aporte definido)
e H da Movimentações (valor definido por aportador), mais B/C/H das linhas
54–73 (seção «À MÃO»). Só número entra (exceto B/C da seção «À MÃO», o nome
da conta — texto, nunca começando com "="), sem fórmula, e o `workbook.build`
confere célula por célula. **Nome de conta: a tela compara o texto EXATO; o
SUMIF do Excel ignora maiúsculas.** Os dois só contam a mesma coisa se a aba
Regras do MODELO usar o MESMO texto do rótulo do painel — "Conta Alfa - banco"
na Regras passaria no Excel e não casaria na tela. **Participante sem valor leva 0, nunca vazio**:
vazio faria `I = IF(H<>"",H,G)` cair no VALOR SUGERIDO e somar dinheiro que
ninguém definiu. A tela passa só os movimentos válidos (destino conta do
painel, valor > 0) e `definidos_validos` — os mesmos que ela soma; o Excel
recusa o resto, para nunca divergir da tela.

O nome do arquivo ("DD MM - completa.xlsx") é o MESMO do painel da aba "Saldo
de pagamentos": se já existe, a tela pergunta antes de substituir. A
atividade é anotada como "dia", que o Início nomeia por `OUTRAS_ORIGENS` (e
não por `ROTINAS`, onde viraria "não rodou hoje" enquanto as abas convivem).

## Visual (21/10/2026)

As quatro tabelas cabem a 1280x800 com o menu aberto e o Windows a 125%: o
Treeview não encolhe coluna, ele CORTA as da direita, então a soma das
larguras de cada `COLS_*` (mais a #0, `LARGURA_CONTA`) é a medida, e só a
coluna de texto (âncora "w") estica na tela larga. A barra de rolagem é
empacotada antes da tabela. Tabela vazia tem `LINHAS_VAZIA` linhas e cresce
com o que está à vista (`_ajustar_altura`, também ao abrir/fechar conta) até
o teto de cada uma. Texto de ajuda quebra na largura do cartão (`_ajuda`,
`wraplength` no `<Configure>`); período e alertas vazios saem do layout.
`aplicar_cores` repassa o `estilo_tabela` (as cores das linhas são tags da
tabela). **Cada tabela soma no máximo 680 a 100%** (as desta aba e as do
Controle de aportes), conferido por `tests/test_layout_1280.py`. Na tabela de
saldos a célula é CURTA (22/10/2026): o digitado aparece como "R$ 250,00 ✎"
(`saldos.celula`) e a SITUAÇÃO como `situacao_curta()` ("não bate", sem o
valor, que é a coluna DIFERENÇA); a frase inteira e o original com o motivo
(`LinhaSaldo.detalhe()`) ficam no rótulo embaixo da tabela, da linha
selecionada. O "(era …)" na célula cortava a coluna a 1280 px. A `ferramentas/galeria.py` fotografa a aba PREENCHIDA com dados
fictícios (`_preencher_dia` → `mostrar_numeros()`), sem mudar o app.

## Conferência editável (entrega 2, 22/10/2026)

O passo 2 deixa o dono LIBERAR um bloqueado (com motivo), DESMARCAR, EDITAR a
forma de pagar, o dado de reembolso e a descrição, e lançar um pagamento À MÃO.
Cada clique é uma linha nova na nuvem (só acrescenta); o estado de um alvo é a
"dobra" dos eventos dele, na ordem do id do banco; "Desfazer" volta ao que o
ERP diz. Tudo chega ao "a pagar", ao mínimo de aporte, à planilha, ao HTML, à
remessa e ao Excel pelo MESMO `Resultado` (`geracao.resultado_da_tela`): sem
decisão nenhuma ele é idêntico ao da entrega 1.

Regras que viraram lei:

- **LIBERADO, EDITADO e À MÃO nunca começam com "APTO"**, então na conferência
  da Remessa nascem DESMARCADOS: liberar não marca remessa sozinho. ATENÇÃO
  grave (valor diverge, documento não bate, JÁ PAGO) continua na frente do
  status; só cedem à liberação os alarmes de forma de pagar, e à edição da
  forma, só "sem dados de pgto".
- **Liberar "já enviado" ou "fora dos Contatos" pede "tem certeza?"**
  (`default="no"`), depois do motivo. Linha de lançamento dividido (com
  `parte`) não se libera nem tem a forma editada.
- **Reembolso exige tipo + dados**: editar o nome arrasta a forma, e o dado não
  pode ser o do fornecedor quando o registro não era reembolso. Tirar o
  reembolso é pelo "Desfazer".
- **Forma de pagar editada** exige chave com tipo declarado ou linha digitável
  que fecha nos DVs. **Pix de 11 dígitos crus (ambíguo CPF/telefone) é
  recusado.** Editar a descrição roda `aviso_de_casamento` (com as MESMAS
  funções do `anexar/matcher.py`: CC e número do documento no fim); só ela
  pergunta antes de gravar.
- **Chave Pix editada vai como foi digitada, com observação** (dono,
  22/10/2026: "se eu editar manual, tem que ir o que eu coloquei"). A
  `geracao` marca o registro (`remessa_dia.CHAVE_EDITADA`) e escreve na Obs
  (planilha, HTML) e a tela na nota (`pagamentos.por_conta(participantes=)`):
  "chave Pix editada à mão", ou, quando a chave é CPF/CNPJ DIFERENTE do
  documento que a remessa usaria (`remessa_dia.documento_sem_edicao`:
  reembolso, senão cadastro de Contatos), "chave Pix editada: CPF/CNPJ
  diferente do favorecido do ERP (<doc mascarado>)". Com a marca e a chave
  CPF/CNPJ, o `preparar` declara no 08.3B o documento DA CHAVE (a Informação
  12 da forma 03 já leva a chave; os dois discordariam); e-mail, celular e
  aleatória seguem com o do cadastro. Sem a marca (Remessa/Retorno sozinha)
  nada muda.
- **Linha digitável editada confere o valor** (dono, 22/10/2026). O valor
  embutido (`ocr_boleto.valor_embutido`, Decimal, lido dos dígitos; zerado e
  arrecadação de REFERÊNCIA = sem valor) contra o do pagamento, ao centavo
  (`conferencia.conferir_valor_da_linha`). Bate: segue. Sem valor: grava com
  a Obs "linha sem valor embutido — confira". Diverge: a tela pergunta "A
  linha digitável é de R$ X e o pagamento é de R$ Y. Gravar mesmo assim?"
  (`passo2.pergunta_do_valor`, `default="no"`); gravada, a `geracao` põe
  "ATENÇÃO — valor da linha diverge" na frente do status (Copiar bloqueado,
  desmarcada na Remessa) e a Obs "valor da linha R$ X ≠ pagamento R$ Y"; a
  tela mostra a mesma nota em âmbar. Linha que não fecha nos DVs continua
  recusada. A conferência é refeita na geração a partir da edição gravada
  (nada novo na nuvem). **Linha nova que BATE derruba o "valor do boleto
  diverge" do boleto antigo do ERP** (`valor_diverge` vira False e o status
  vira só EDITADO; decisão do coordenador, 22/10/2026); sem valor ou
  divergindo, o alarme antigo continua.
- **À mão: só remover.** Não se edita nem se desmarca: remove-se (com motivo)
  e lança-se de novo. **À mão em conta PF é recusado** (a PF é paga pelo
  celular, fora do HTML). Com link do lançamento: não paga título já pago, de
  outra conta, nem mais que o em aberto (somando o que já está à mão para ele);
  herda CC/NF/OC para o Anexar casar. Sem link, avisa que o Anexar não tem o
  que casar.
- **À mão NUNCA vai na remessa CNAB** (`geracao.para_a_remessa`): sem
  lançamento do dia, não há referência para retorno nem baixa. No HTML o id é
  `<lançamento>#mao:<n>`.
- **Durante a gravação**, geradores, aportes e Buscar ficam apagados
  (`passo2.botoes`); a gravação é seguida de releitura da nuvem, também quando
  falhou, e releitura que falha limpa a tela e pede nova busca (nunca número
  velho).
- **Nuvem com erro: os geradores perguntam** (`passo2.pergunta_ao_gerar`,
  `default="no"`): "as decisões de hoje (liberados, desmarcados, edições, à
  mão) NÃO estão aplicadas". Nuvem ainda não lida (`SEM_NUVEM`) só apaga os
  botões.
- O iid da tabela é a chave **(id, parte_linha)** (`passo2.chave_da_linha`,
  "<id>|<dígitos da linha>"), estável entre recálculos — nunca a posição; a
  chave igual (id vazio) ganha "#2", "#3"… para o Treeview não recusar.

## Reembolso dos sócios no cartão 2 (28/10/2026)

Pedido do dono: "dar opção aqui de escolher se vai ter reembolso para jv e
jc ou não". A caixa "Reembolso para <nomes do `confirmar_antes.json`>"
fica na linha dos botões do cartão 2, ligada ao abrir. Desligada,
`geracao.sem_reembolsos` acrescenta à conferência eventos DESMARCAR locais
(id acima de todos os da nuvem, motivo `MOTIVO_SEM_REEMBOLSO`) para cada
linha cujo reembolso (o do documento ou o nome editado na tela) é de uma
dessas pessoas (`html_pagamentos.e_reembolso_de`). O frame usa essa
conferência (`_conferencia_que_vale`) no `por_conta`, no
`resultado_da_tela` e no "Marcar agendados": a linha some do a pagar, da
planilha, do HTML e da remessa pelo caminho do "Desmarcar". Nada vai à
nuvem. A pergunta "Incluir reembolso…?" do HTML saiu desta aba; com a
caixa desligada, o HTML de pessoa física ainda passa por
`tirar_reembolsos` (essa lista não passa pela tela).

Revisão de dinheiro do mesmo dia: (1) quem é reembolso é a régua do
`tirar_reembolsos` — o `reembolso_para` dos registros de
`confirmacao.remontar(entradas, ids_liberados=<todos os não aptos>)`, com o
nome editado por cima —, não só a `Linha` (que não sabe da observação
"REEMBOLSAR X" nem do documento de quem não é sócio); (2) trocar a caixa
remonta a lista do "Marcar agendados" já montada; (3) linha desmarcada SÓ
pela caixa recusa toda ação (`geracao.so_pela_caixa`): o "Desfazer" gravaria
DESFAZER na nuvem e apagaria a edição real; (4) quem a caixa tirou vai ao
Registro ao trocar e ao gerar o HTML (homônimo pelo prenome aparece).

**Um a um com a caixa desligada (dono, 10/11/2026)**: "alguns reembolsos o
JV ou o JC pedem para incluir, outros não". «Incluir mesmo assim» numa
linha tirada SÓ pela caixa (`so_pela_caixa`) pergunta (padrão não) e põe o
id em `_reembolsos_incluidos` — memória da tela, como a caixa, nada na
nuvem; zera quando o dia de trabalho (`periodo.fim`) muda.
`sem_reembolsos(incluidos=)` e `tirar_reembolsos(incluidos=)` pulam esses
ids, então tela, a pagar, planilha, HTML, remessa e agendados concordam.
Bloqueada também, a linha volta como bloqueada e o «Incluir mesmo assim»
seguinte é o de sempre (motivo, nuvem). «Desmarcar» numa incluída a tira
de novo, também só na tela. A PF do HTML (que não passa pela tela) não tem
como ser escolhida um a um.

## Reler só os lançamentos (10/11/2026)

Botão ao lado do Buscar (dono: "faço alterações / acrescento coisas no ERP
e quero reler"). `reler_lancamentos` → `_t_ler(periodo, contas)` com o
MESMO período e os saldos já lidos: relê pagamentos, anexos e a nuvem do
dia (as decisões são sobre os lançamentos), e não relê saldos do ERP, o
Sicoob nem o Controle de aportes; `_lido_no_dia` fica o do Buscar. A tela
velha fica à vista com os botões do dia apagados até a nova chegar; falhou,
ela continua valendo e os botões voltam (`_drain`, "botoes"). O "Marcar
agendados" já montado é remontado.

## Lançamento dividido em N boletos (entrega 5, tarefa 3b)

`boletos_somados` faz N linhas com o MESMO id; cada `confirmacao.Linha` e cada
`pagamentos.Pagamento` leva `parte` ("k/N") e `parte_linha`. As decisões do
dono continuam por id:

- **Desmarcar** tira as N partes (o diálogo diz "saem as N partes");
  **editar a descrição** vale para as N.
- **Liberar** e **editar forma de pagar/reembolso** de linha dividida são
  RECUSADOS (`conferencia.recusa_de_dividido`: "lançamento dividido em N
  boletos: edite/libere no ERP ou pague as partes como estão"). Liberação ou
  forma editada que chegue pela nuvem também não vale (`geracao`,
  `pagamentos.por_conta`), e a tela e os arquivos concordam.
- **Já enviado é por id**: uma parte já saída segura TODAS (lado seguro).
- **Agendado**: o índice único é (dia, alvo), então o lançamento vira UM
  agendado com a SOMA das partes que saem e `foto["partes"]` (linha e valor
  de cada uma); a lista do diretor soma igual.
- **Baixa no ERP**: na Remessa/Retorno, pago de lançamento dividido que veio
  da tela nova fica "de fora" (`baixa_erp.MOTIVO_DIVIDIDO`, "baixe no ERP
  quando todos saírem"), pelos `divididos_do_resultado(self.resultado)`.
  Resultado montado pela própria Remessa não tem `parte`: nada muda.

## Agendados (entrega 2)

O passo 6 grava uma FOTO de cada pagamento marcado (valor, em aberto, forma,
favorecido); "Agendados a confirmar", no topo, lista o que ainda não teve
resposta final. **Nada se resolve sozinho.**

- **Pré-marca de "pago" só com prova**: baixa no ERP (`paid` OU `markedAsPaid`,
  inteira, ou parcial batendo ao centavo) ou retorno "ok" do banco numa remessa
  do dia do agendado ou depois (`nuvem_do_dia`: envio sem `gerado_em` ou
  anterior ao agendado não vale). A prova por comprovante baixado fica para
  depois: `prova_extra` é o ponto de extensão e nunca vence "sumiu"/"mudou".
- **Restante 0 sem baixa** = "baixa sem confirmação — responda", sem pré-marca,
  mesmo com retorno "ok". **"Sumiu" e "mudou" só saem com resposta**; sem a
  foto do valor em aberto, ou sem o valor em aberto do ERP, também é
  "responda". Sem releitura do ERP nunca se diz "sumiu".
- Respostas: pago, não saiu (motivo de 3 letras ou mais), reagendado (data de
  hoje em diante; continua pendente). A resposta TIRA a marca ☑
  (`marcas_iniciais`: o id cuja última resposta mudou volta desmarcado, também
  quando a resposta veio de outra máquina).
- **"Pago" SEMPRE pergunta** ("Gravar N como pago?", `default="no"`), listando
  favorecido, valor e a prova com a hora ("baixa no ERP — lida às 08:12", ou
  "da última busca"); o item sem prova aparece como "SEM prova — confira".
- Já marcado hoje não se marca de novo (índice único dia + alvo): remarcar é
  responder "reagendado" com a data de hoje. As repetidas viram recado.
- **"Sumiu" só com o 404 do ERP (05/11/2026).** A tela disse "título sumiu
  do ERP" para 79 títulos PAGOS, e a lista chegou a 85 sem resposta. A
  releitura agora é em janelas curtas (`agendados.janelas_de_releitura`:
  cada data ± `FOLGA_CURTA`, juntando as que se tocam) — a janela única de
  ~70 dias levava de 1 a mais de 3 minutos por página de 500, medido. Título
  ausente das janelas é perguntado ao `/overview` (`MCApi.existem`):
  404 → "sumiu (excluído)" (erro); existe → "vencimento mudou; confira"
  (atenção); sem resposta → "não achei na releitura; confira" (atenção).
  `LidoDaNuvem.existe` guarda isso para o "Autenticar no banco".
- **O cartão diz quantos são** (`passo67.resumo_agendados`: esperando, de
  quantos dias, com prova, marcados), tem «Marcar os provados»
  (`marcar_provados`, só os `pre_marca`; o "Pago" continua perguntando) e
  marca "agendado Nx" no mesmo lançamento pendente em mais de um dia.
- **A releitura depois de gravar relê a nuvem (`reler_tudo`), NÃO o ERP**:
  pendente antigo guarda a situação da última Buscar, e um pago no ERP durante
  o dia só aparece pré-marcado no próximo Buscar. É o lado seguro.

## Autenticar no banco (29/10/2026, pacote 2 da spec)

Spec: `docs/superpowers/specs/2026-10-29-aporte-dos-socios-e-autenticar-design.md`.
Ordem do dia do dono: 1º conferir no banco o que foi pago antes, 2º saldos,
3º aportes.

- **O cartão "Agendados a confirmar" fica sempre no topo** (vazio, diz o que
  fazer), com o botão «🔎 Autenticar no banco» (`AutenticarNaTela`).
- **Precisa do Buscar antes**: é ele que relê os títulos no ERP; sem
  releitura, `agendados.situacao` não pré-marca nada, nem com prova do banco.
- **A prova é `prova_extra`**: `nuvem_do_dia.com_provas_do_banco` refaz a
  situação com o título e o envio guardados na leitura (`LidoDaNuvem.titulos`,
  `envios`, `relido`) — a prova do banco nunca vence "sumiu" nem "mudou";
  quando não prova, o que o banco disse vai na frase ("· banco: …"). O que
  passou a ser provado nasce ☑ (`autenticar.marcas_com_provas`); o "Pago"
  continua perguntando e nada vai à nuvem sem ele.
- **Casamento** (`autenticar.autenticar`): mesma conta do ERP; data entre o
  dia anterior ao agendado e hoje; código de barras (código dos dois lados e
  diferente tira o par), senão valor + descrição colada pela régua de
  `agendamentos_sicoob.mesma_descricao`; favorecido só desempata. Grupos de
  quem disputa quem: só prova o grupo completo com o mesmo número dos dois
  lados (2 agendados iguais × 2 pagamentos iguais pré-marcam; 2 × 1 não).
  Dividido em N boletos: cada parte pelo seu código, só com todas.
- **A foto do agendado guarda a linha e a descrição colada**
  (`agendados.dados_do_html` do `Resultado` que vai ao HTML; chave do à mão =
  a do HTML, `<lançamento>#<alvo>`). Agendado antigo, sem elas, casa só por
  valor + descrição do ERP.
- **Sicoob** (`autenticar_sicoob`): só listas; a conta aberta é conferida
  antes; comprovante só EFETIVADO e sem Pix (o espelho TRANSF.PIX sai: o Pix
  vem só da lista de Pix); o comprovante é aberto em HTML (sem PDF, sem
  arquivo) só quando a lista não traz código/descrição e há agendado de mesmo
  valor (dono, 29/10/2026). Duas contas do ERP no mesmo número não são lidas.
  **Medido em 29/10/2026 com o login do dono** (sondas só de nomes de
  campo, 3 contas do Sicoob e 2 do Inter): a lista de
  comprovantes do Sicoob traz `codigoBarras` (44) nos títulos e NENHUMA
  descrição — a Observação (a descrição colada) e a linha digitável estão no
  HTML do comprovante; convênio vem sem código na lista. O Pix do Sicoob traz
  `descricao`, `destino.nome`, `estado` FINALIZADO_SUCESSO e `tipo` DEBITO
  (`PIX_EFETIVADO`, `PIX_SAIU`). No Inter: a 2ª via traz
  `pagamento.codigoBarra`/`linhaDigitavel`, `descricao` e `pagamento.status`
  EFETIVADO; o extrato Pix mistura enviados (`tipo` D) e recebidos (C), com a
  descrição em `detalhePix.campoLivre`; o **extrato completo** (BFF
  `cd.web.bancointer.com.br/ib-pfj/cc/extrato/bff/v2/home`) traz o saldo
  (`balance.data.balances[DIGITAL_ACCOUNT].available`) — **numa das contas PJ o
  saldo só aparece ali**, a tela inicial não pede o `/cc/saldo/v3/` da Prova
  de saldos — e as transações com direção, valor, descrição e quem recebeu
  (`do_extrato_inter`, `saldo_do_extrato_inter`).
- **Travas**: thread `sicoob-autenticar`; entra no `sicoob_ocupado` da aba
  e pergunta `outros_no_sicoob` (Extratos, Baixar, Reler Sicoob, Conferir
  agendamentos das duas abas, Prova de saldos); todos esses perguntam a ele.
- **Revisão de dinheiro (29/10/2026)**: (1) recusa sem Buscar DE HOJE e sem
  o ERP relido na leitura (`autenticar_na_tela.recusa`; o `reler_tudo` depois
  de gravar na nuvem só relê a nuvem) — senão "valor mudou" ficava escondido
  pelo título de ontem; (2) o pagamento só vale até `FOLGA_DEPOIS` dias depois
  do dia do agendado ou do vencimento da foto, o que vier depois — sem teto,
  um pendente velho olhava semanas e um pagamento recorrente (ou o de um
  remarcado já respondido) o provava; (3) Pix só prova com `estado`
  FINALIZADO_SUCESSO e `tipo` DEBITO (medido) — sem eles, falha fechada;
  (4) foto com `partes` (mesmo UMA) casa só pela linha de cada parte, nunca
  pela `foto["linha"]` (a da 1ª parte do HTML), e parte nunca casa por
  descrição; o valor bate ao centavo também no código de barras; (5) a ☑ só
  muda para quem mudou de pré-marca (perdeu a prova perde a marca; quem o
  dono desmarcou e não mudou fica desmarcado); (6) descrição do banco mais
  curta que a colada só vale com `CORTE_DO_BANCO` caracteres ou mais (A
  MEDIR) — "… LT 10" não prova "… LT 10 E 11".
- **Inter (29/10/2026, `autenticar_inter`)**: depois do Sicoob, uma conta
  por vez, cada uma com o seu QR, pela sessão do `inter_saldo.ler_conta` da
  Prova (conta conferida, saldo, print) com o gancho `extra`: extrato Pix (só
  enviados), 2ª via PAGAMENTO/DARF (só EFETIVADO) e o extrato completo, de
  onde só entra a saída que NÃO é Pix e não tem par de mesmo valor e dia na
  2ª via (`do_extrato_sem_repetir`: é o convênio). Contas pela régua da Prova
  (`contas_a_ler`: `contas_mc` + um login por empresa; duas contas do ERP no
  mesmo login não são lidas). Lista que falha deixa a conta "não lida" (nunca
  "nada no banco"). **O saldo lido vai para `DD MM - saldos do inter.json`**
  (`gravar_saldos`) e a **Prova de saldos o usa no mesmo dia sem pedir o QR
  de novo** (`prova_na_tela._saldo_do_autenticar`, com a hora e o print do
  Autenticar). `ComprovantesFrame.inter_ocupado` passa a contar o Autenticar.
  **Revisão de dinheiro do Inter (29/10/2026)**: só vale a resposta do BFF
  `v2/home` com HTTP 200, e o corpo tem de trazer `transactions.data` (lista)
  — senão a conta fica "não lida", nunca "nada no banco"; do extrato completo
  sai todo tipo com "PIX" e toda saída com par de mesmo valor e dia no
  extrato Pix (qualquer direção) ou na 2ª via (qualquer status); saída com
  ENTRADA de mesmo valor no mesmo dia ou depois (estorno) não prova; 2ª via
  sem `pagamento.status` EFETIVADO não prova; o arquivo do saldo guarda o
  NÚMERO da conta conferida e a Prova só o usa com o mesmo número (vazio de
  um lado = lê de novo) e lido há até `IDADE_MAXIMA_MIN` (120) minutos; o
  `lido_em` é a hora do saldo, antes das listas; o saldo em texto só vale
  com dois centavos ("R$ 1.234" sem centavos é recusado).
- **Falta (pendente na spec)**: os aportes do dia anterior.

## Lista do diretor (entrega 2)

Passo 7: uma linha por conta que tem agendado, com NOME CURTO (por conta, na
nuvem, 1 a 60 caracteres, sem quebra de linha nem tab, nunca igual ao de outra
conta), ordinais alternáveis e a ordem de ontem como SUGESTÃO; a ordem que o
dono arrumou hoje vale sobre a de ontem. As setas não cruzam a fronteira
numerados × demais. **"Copiar para o WhatsApp" exige nome curto único em todas
as linhas** (linha sem nome é recusada, com a lista dos rótulos e o aviso para
usar «Nome curto…»); copia primeiro e só então grava a lista (falha ao gravar
só avisa: perde-se a sugestão de amanhã). Dinheiro em `Decimal`; valor zero ou
negativo não entra.

**Uma mensagem por conta** (dono, 28/10/2026: "ando mandando banco por banco
pra facilitar a conferência dele"). Numa segunda linha de botões do cartão 7:
«Copiar a linha» (a selecionada; também o duplo clique) e «Copiar a próxima»
(a primeira ainda não copiada, que fica selecionada). O texto é o do
`texto_whatsapp` linha a linha (`lista_diretor.mensagens_whatsapp`; a
primeira sem ordinal leva "Demais:" em cima), a linha copiada ganha "✓" na
ORDEM e as copiadas valem para o dia de trabalho (`_copiadas`, outro Buscar
no mesmo dia não apaga). Cada linha exige nome curto, como o Copiar inteiro;
a primeira cópia do dia grava a lista na nuvem (sugestão de amanhã). O
diretor confere reagindo à mensagem de cada conta no WhatsApp e responde em
cima da que deu erro — o nome da conta já está nela.

**Nome curto sugerido** (pedido do dono 22/10/2026: "fazer por IA isso e
deixar meio que pronto, não consegui copiar"). Conta sem nome gravado nasce
com a sugestão de `lista_diretor.sugerir_nomes` (regra fixa, sem IA nem
rede): tira o banco do fim quando a lista inteira é do mesmo banco (senão
fica curto, "Obra - Inter"), sufixos jurídicos (LTDA, SPE [I], S/A, ME,
EIRELI, EPP) e números de conta; encurta PARTICIPAÇÕES/SUBCONTA/ENGENHARIA/
INCORPORAÇÕES/EMPREENDIMENTOS; "SUBCONTA 12345-6" vira "Sub. 12345"; Title
Case (sigla sem vogal fica maiúscula). O banco sai também quando é um trecho
só dele no MEIO do rótulo ("EMPRESA - SICOOB - SUBCONTA 30001-1" → "Empresa
Sub. 30001"); rótulo que é só banco e número vira "<Banco> <número curto>"
("SICOOB 40001-1" → "Sicoob 40001"); nunca o banco duas vezes. Sugestões são ÚNICAS entre si e
diferentes dos nomes gravados de outras contas: empate desempata pelo número
da conta (5 dígitos), depois banco, depois contador, em ordem alfabética dos
rótulos (a ordem de chegada não muda nada). A tela mostra "~ nome"
(`sugerido`), o Copiar aceita (só recusa linha sem nome nenhum), «Nome
curto…» abre já com a sugestão e «Gravar sugestões» grava todas num pedido
só (`gravar_nomes_curtos`).

**Ler o lançamento com a aba do ERP fechada** (22/10/2026,
"TargetClosedError"): `lancamento_do_erp.ler_pela_aba` reabre pelo
`garantir_sessao` e lê UMA vez de novo; fechou de novo, o recado é "O Chrome
do app fechou a aba do ERP; clique em Ler de novo". A causa estava em
`MCClient._abas_do_robo`, que punha a `self.page` FECHADA na lista e a
adotava como logada. Excel do dia aberto no Excel (errno 13) vira o recado
de `recados.excel_aberto` só quando o erro é sobre o PRÓPRIO .xlsx do dia
(caminho comparado sem barra nem caixa); outro `PermissionError` (pasta, modelo,
OneDrive) mostra o erro de verdade.

## Sem nuvem, a entrega 2 trava (falha fechada)

Sem nuvem lida (erro ao ler, ou sem login) a tela volta ao comportamento da
entrega 1, com o recado no topo (`lbl_nuvem`): botões do passo 2, de agendados
e da lista apagados e nada grava. A nuvem que falha ao LER devolve
`Conferencia()` vazia e pendentes vazios com `erro`, e os geradores perguntam
antes de gerar (ver acima). A nuvem só acrescenta e só para conta liberada
(`privado.e_ativo()`); quem fez e quando são carimbados pelo servidor.

## Aba "Controle de aportes" (entrega 3, 22/10/2026)

Mora neste pacote (`controle_*.py`) por ser do mesmo projeto e para não
pedir pasta nova no `build.yml`. Grupo DIÁRIO, no FIM (chave `cap`, sem
Ctrl+N), invisível ao aprovador. **Não escreve no Mais Controle.**

| Módulo | Decide |
|---|---|
| `controle_aportes.py` | a conta (aportou = já aportado antes da abertura + recebimentos do ERP; nível = maior aportou÷parte; deveria = nível×parte; para igualar = deveria − aportou), quem é o aportador, sem dono, apontamentos, formulário |
| `controle_erp.py` | `GET receipt-installments` por conta × natureza (Aporte de Capital, Aporte de Investidor), pela aba do robô |
| `controle_nuvem.py` | `controle_aporte_conta`, `_aportador`, `_atribuicao` (ler: e_ativo; escrever: e_admin) |
| `controle_frame.py` | tela fina; nuvem numa thread própria |
| `relatorio_aportes.py` / `relatorio_aportes_pdf.py` | o relatório de aportes e distribuições para o sócio (25/11/2026, ver o fim desta seção) |

**Aportador = Cliente do recebimento pelo nome COMPLETO** (`util.norm_espaco`),
contra os aportadores daquela conta; o resto vai para "Sem dono", fora da conta
até o dono apontar. Apontamento guarda o valor: se o ERP mudar, volta para sem
dono ("apontado com R$ X; agora R$ Y"). **Filtros conferidos**: a mesma parcela
em duas contas, duas naturezas ou na conta de contraprova PARA a leitura. Medido
em 22/10/2026: o LISTAR devolve por item só `customerName` (sem `customerId` e
sem nome de conta), então o caminho pelo id do Cliente está dormente e a defesa
real é duplicidade entre contas + contraprova. Proporção é PRÓPRIA (não a aba
Regras do MODELO, nem viva da `subconta_investidor`, que entra só como sugestão
e aviso de divergência). Distribuição de lucro não abate. Dívida da abertura
cortada no centavo a favor do devedor (o líder nunca passa a dever 0,01).
**Leitura duvidosa derruba a CONTA, com erro e sem número** (onda final,
22/10/2026): parcela repetida, recebimento fora do período pedido (abertura..hoje;
data com fuso vira data de Brasília, `data_do_erp`) e recebimento zero ou
negativo (estorno) — nunca somam nem ficam "sem dono". Apontamento perde para o
Cliente do ERP quando este passa a identificar OUTRO aportador (ou um aportador,
num "não é aporte"): volta para sem dono, sem coluna nova no banco, e
`apontar` recusa a escolha que contradiz o Cliente (`conflito_do_apontamento`:
"o Cliente no ERP aponta para X — corrija o Cliente no ERP ou aponte para ele").
`gravar_conta` em alteração também recusa se o nome, a abertura ou o `ativa` da
conta mudaram desde que o formulário abriu, e nunca manda `ativa`. Recebimento
parcial (`plannedValue` ≠ recebido) só alerta. A nuvem que volta com 1000 linhas
(o `max_rows`) é recusada (`LeituraCortada`), e `gravar_conta` recusa se o banco
mudou nome, parte ou já aportado depois que o formulário abriu.
**Conta desativada (`ativa = false`) some da aba e só se reativa pelo painel do
Supabase — de propósito**: a aba não tem botão de desativar nem de reativar.

**Contas somadas (12/11/2026).** Os sócios da conta-mãe aportam na Inter OU no
Sicoob da mesma empresa; o controle lia só a conta cadastrada e um aporte de
R$ 28 mil no outro banco ficou de fora ("deve 291 mil", certo 263 mil).
`ContaControlada.somadas` (coluna `controle_aporte_conta.contas_somadas`,
migration `20261112100000`, escrita SÓ pelo painel, como o `ativa`) lista as
outras contas do ERP cujos aportes contam nesta, como um caixa só.
`pares_para_ler` gera um `Par` por conta do ERP com o MESMO rótulo; uma
somada que não casa derruba a conta inteira (número parcial com cara de
certo é pior que erro), e a mesma conta do ERP em duas contas do controle
derruba as duas. `ler_recebimentos` lê e confere o filtro POR CONTA DO ERP
(`conta_id`) e só depois soma no rótulo — a mesma parcela nas duas contas
continua parando a leitura. A tabela mostra "CONTA + SOMADA"
(`rotulo_da_conta`); `conta_erp` continua sendo a chave de tudo (aviso de
igualar, sócios da mãe). Editar a conta pelo formulário não toca na coluna.

**Só nas contas que precisam de aporte (dono, 18/11/2026)**: "na hora que
eu desmarcar a caixa, tirar somente das contas em que precisam de aporte;
as que tiverem dinheiro suficiente para pagar as contas do dia e os
reembolsos não precisam tirar" — os reembolsos se acumulavam. A caixa
desligada passa `ficam_nas_contas` a `sem_reembolsos`, uma lista POSITIVA:
`geracao.contas_que_cobrem_com_reembolso` monta o painel do cartão 3 com a
conferência da NUVEM (os reembolsos DENTRO do a pagar) e
`contas_que_cobrem(painel, saldos)` devolve as linhas VIVAS com saldo do dia
menos as de `minimo > 0` ou sem saldo — o painel só LISTA quem tem algo a
mostrar, então a lista sai dos `saldos`. O reembolso fica só se o rótulo da
conta da linha está ali; linha morta, ignorada, fora do painel ou sem saldo:
sai, como antes. O saldo do dia é o do BANCO quando há (digitado, senão o
lido do Sicoob/Inter) e só sem ele o do sistema. Conta a conta, uma vez:
tirar não devolve nenhum à conta que passou a cobrir; o aporte já digitado
não conta. **Revisão de dinheiro do mesmo dia**: (1) o HTML da tela chama
`tirar_reembolsos(so_pessoa_fisica=True)` — antes ele tirava de novo das
contas PJ e o reembolso que a conta paga sumia só do HTML; (2) a decisão
depende de saldo e movimentos, então `_recalcular` chama
`_acompanhar_reembolsos`: mudou quem sai sem ser pela caixa, pelo «Incluir»
ou por um Buscar novo, refaz o «Marcar agendados» e diz no Registro quem
voltou e quem saiu; (3) «Desmarcar» num incluído confere se ele saiu mesmo
e, se a conta cobre, segue para o Desmarcar de sempre (nuvem). O Registro
diz quem ficou ("fica (a conta paga sem aporte)"). O HTML de pessoa física
continua tirando todos. Testes: `tests/test_reembolso_so_onde_falta.py`.

**Relatório de aportes e distribuições (25/11/2026, pedido do dono).** Botão
"Gerar relatório…" no cabeçalho da aba, aceso só com uma leitura INTEIRA à
vista e nada lendo (qualquer papel que vê a aba: é só leitura). Formulário:
a conta do controle (só as que leram sem erro), o sócio (um aportador ou
"Todos os sócios") e o período (01/01 do ano até hoje; até depois de hoje
vira hoje). A leitura roda na vaga da aba (`dona=self`) e é SÓ GET.
`relatorio_aportes.py` (puro) e `relatorio_aportes_pdf.py` (Pillow, A4 em
pé, a escolha da Prova de saldos — sem lib de PDF nova e sem aba nova no
Chrome, que viria para a frente da pessoa). Regras:
- **Aportes** = os mesmos recebimentos do Controle, lidos de NOVO no período
  pedido (`ler_recebimentos` com os pares começando no "de"; antes da abertura
  do controle também vale). De quem é cada um sai de
  `controle_aportes.dono_do_recebimento`, extraída do `apurar` para os dois
  nunca discordarem (apontamento, conflito com o Cliente, "não é aporte").
  Leitura duvidosa (repetido, fora do período, zero/negativo) PARA, sem PDF.
  A conta de cada aporte vem do `onde=` de `ler_recebimentos` (o LISTAR não a
  traz e as somadas se juntam no mesmo rótulo).
- **Distribuições** = `pagos_de_distribuicao`: `paginated-result` mês a mês
  (janela grande dá "Failed to fetch") com `accountIds` de cada conta,
  `categoryIds` da DISTRIBUIÇÃO DE LUCROS (`categories/all`, falta ou repete
  PARA) e os `FILTROS_NEUTROS` — sem eles a tela com centro de custo escolhido
  devolve lista curta com cara de completa (e sem a herança da tela o ERP dá
  400, medido). O filtro do ERP só encurta: `distribuicoes_dos_pagos` confere
  categoria, conta e favorecido (`paidTo`, nome completo, sem acento/caixa).
  Distribuição para empresa não é do sócio e fica fora — mas AVISADA, como
  o aporte sem dono (`distribuicoes_fora`: favorecido que não é sócio da
  conta, ou outra categoria; para outro sócio da conta num relatório de um
  só, não). Repetido sai pelo SUB-pagamento (`paidId`), depois do
  `montar_pagos` — não se sabe se o `paids[]` vem inteiro ou recortado pelo
  filtro de conta —, e o mesmo com valor/data/conta diferentes PARA. A data
  é o `payingDate` cru lido por `data_do_erp` (Brasília), como os aportes.
  Revisão de dinheiro do mesmo dia; ficou de fora, anotado: parâmetro
  herdado da tela de Pagamentos que não está nos `FILTROS_NEUTROS`
  (fornecedor, busca) ainda encurtaria a lista sem erro.
- **O PDF vai ao sócio**: resumo por sócio (com mais de um) e mês a mês,
  depois o detalhe dos aportes (DATA, CONTA = só o banco, QUEM APORTOU, VALOR)
  e das distribuições (SAIU DE, PARA). Sem saldo, sem "para igualar", sem nota
  interna. Grava em `<pasta do app>/Relatórios de aportes/` e abre.
- **Sem dono no período fica FORA e a tela pergunta antes de gravar**
  (`texto_do_fora`, somado por Cliente, maior primeiro; um a um no Registro).
  Medido na Buritis em 25/11/2026 contra o relatório conferido à mão: as 17
  distribuições batem (R$ 560.000); dos 59 aportes, 39 casam pelo Cliente e
  20 (R$ 287.000) têm a própria empresa ou ninguém de Cliente no ERP — o app
  não chuta pela descrição (regra da aba); corrige-se o Cliente no ERP.
  Testes: `tests/test_relatorio_aportes.py`, `tests/test_relatorio_aportes_tela.py`.

## Primeira leva de velocidade (19/11/2026)

Pedido do dono: "todo dia vou gerar o html de pagamentos do dia e ele demora,
e geralmente pego umas datas anteriores". Medido nos registros de 22/09 a
18/11: gravar o HTML é local e rápido; a demora é a leitura, e desde 09/11 o
que mais custava era a leitura CAIR nos saldos (Chrome do app sem responder,
48 s por queda, 9 quedas em 18/11). Regras em `decisoes.py`, com
`tests/test_tela_do_dia_primeira_leva.py` e `tests/test_leitura_so_o_que_entra.py`.

- **Saldo que falha não joga fora a leitura** (`decisoes.tentar_de_novo`): no
  fim do Buscar os saldos são pedidos até `TENTATIVAS_DO_SALDO` (2) vezes, com
  1 minuto entre uma e outra, só para `ErpError`; o Parar desiste na espera
  (cada pedido já tem a fila e a segunda tentativa do `erp.central`, de
  18/11/2026, por dentro — por isso só duas). A
  ordem não mudou (saldo DEPOIS da lista, pela revisão de 10/11/2026). Falhando
  as duas, o recado é o de sempre e nada vai para a tela.
- **Aba PF: a lista de contas que falha usa a guardada**
  (`decisoes.contas_ou_as_guardadas`): só `ErpError`, só quando já há
  `contas_pf.json` e contas marcadas; o saldo vai em branco (saldo velho não
  se mostra) e o cache não é regravado. Na primeira geração (todas as contas)
  a falha sobe como antes. `acessos.json` estragado (`ErpErro`) continua
  parando tudo.
- **Aba PF pede só o que vai ser pago** (`ler_pagamentos(contas_escolhidas=)`):
  lista de anexos e detalhe só dos lançamentos a pagar das contas marcadas;
  o que vira "a pagar" no meio da leitura entra em `titulos_nao_lidos` (sai
  "anexos não lidos", nunca "sem anexo"). **Na PJ nada mudou**: a
  Remessa/Retorno (`receber_apuracao`, "incluir pagos") e o HTML de pessoa
  física leem `leitura.anexos`/`overviews` das outras contas.
- **Tempo de cada etapa** (`LeituraDosPagamentos.tempos`,
  `leitura_do_dia.resumo_dos_tempos`): vai ao Registro, ao `diagnostico.log`
  e ao `atividade.jsonl` ("Leitura do dia" e "HTML das PF", com `segundos` e
  `etapas`; a falha grava `resultado="erro"`). Antes só a falha deixava rastro.
- **"Em aberto até hoje"** (`textos_em_aberto`, `dias_a_lembrar`): botão ao
  lado do "Hoje" na PJ e na PF; vai de N dias atrás até hoje, e N é o recuo
  da última busca até hoje que passou da sugestão (7 na primeira vez; nunca
  além do máximo do Buscar). PJ e PF lembram cada uma o seu, em
  `pagamentos_do_dia_preferencias.json` ao lado do exe.
- **Revisão de dinheiro (19/11/2026)**: (1) saldo que só veio na nova
  tentativa põe `decisoes.aviso_de_saldo_atrasado` no topo dos avisos da
  leitura (baixa desfeita ou título criado nesse meio daria aporte mínimo
  baixo): manda «Reler só os lançamentos» antes de mandar aportes ou gerar o
  Excel; a lista não é relida sozinha; (2) com a lista guardada da PF, só a
  ESCOLHA de hoje é gravada no `contas_pf.json`, com as contas da última
  leitura boa; (3) `titulos_nao_lidos` olha o título E o id: parcela que entra
  no meio num título já pedido fica sem o detalhe (onde mora "PAGAR PARA").
  Em aberto: o Parar durante a espera do saldo fecha com "Não consegui ler o
  dia", e não com "interrompida".
