---
paths:
  - "pagamentos_dia/**"
  - "tests/test_pagamentos*.py"
  - "tests/test_remessa*.py"
---

# Arquitetura: pagamentos_dia/

> Trecho da seção "Arquitetura", movido do `CLAUDE.md` em 21/09/2026 sem mudar uma palavra.
> Carrega sozinho quando o Claude lê um arquivo dos caminhos acima.
> Mudou o código? Atualize AQUI — este é o lugar deste texto agora.

- `pagamentos_dia/relatorio.py` — regra de negócio + Excel do relatório dos
  pagamentos do dia (uma aba por conta). Sem navegador e sem tkinter, então
  roda inteiro em teste. Cinco coisas aprendidas lendo a API de produção:
  (1) **boleto ganha de Pix** sempre que houver boleto anexado — o
  `tradePayablePaymentMethod` diz "Pix" só porque o fornecedor tem chave no
  cadastro, e pagar por pix um título que veio com boleto duplica o pagamento;
  (2) `remainingValue` vem **0.0** em título quitado (o valor está em
  `sumOfPaidValues`) — usar só ele zerava o total; (3) `extension` vem COM
  ponto (".pdf"); (4) contas de água/luz se identificam pela **UC e pelo
  endereço**, não pelo "número da NF" (que ali é o número da fatura), e a UC
  aparece no NOME do anexo — dá para conferir sem baixar; (5) o cruzamento
  distingue **DIVERGE** (o documento contradiz o lançamento → ATENÇÃO) de
  **?** (não deu para verificar → não alarma). Alarme falso ensina a ignorar
  alarme. A chave de acesso de 44 dígitos no nome do anexo entrega número da
  NF e CNPJ do emitente de graça.
  `montar_registros` devolve um `Resultado(contas, omitidos)`: **omitir não é
  apagar**. Enquanto "não entrou" era um `continue` mudo, descobrir que uma
  regra errou dependia de sentir falta de um pagamento — o que só acontece
  depois do vencimento. Os omitidos viram a aba "NÃO ENTRARAM", com o motivo
  de cada um, e não somam no TOTAL de conta nenhuma. Três consequências que
  não são óbvias: (a) linha **JÁ PAGA escapa das regras de omissão** — ali
  "sem forma de pagar" é o normal, não defeito; (b) "sem forma de pagar" só
  vale quando NÃO HÁ documento anexado: boleto que virou foto e o OCR não
  fechou continua na planilha, porque alguém abre o anexo e digita. **Isso
  só valia para a foto cujo NOME diz boleto/fatura** (`escolher_pdf_do_boleto`
  devolve o "explícito" mesmo sem ser PDF): a foto de celular de nome neutro
  ("IMG-…-WA0001") caía em "sem forma de pagar" todo dia (dono, 18/12/2026:
  duas contas de concessionária fotografadas em papel). Desde então
  `foto_do_boleto` é o plano B do ramo Boleto, como o `anexo_para_pagar_a_mao`
  é do Pix: imagem que não se anuncia contrato/medição/"pagar para"/
  autorização → "ATENÇÃO — sem dados de pgto", Obs "Boleto só em foto —
  abrir o anexo…", sem Copiar e recusada na remessa. Só foto: PDF ou
  planilha soltos continuam fora. **Falha fechada** (revisão de dinheiro do
  mesmo dia): QUALQUER comprovante no título — nome, `_COMPROVANTE_FORTE` ou
  `_COMPROVANTE_NA_FOTO` ("comprovante de Pix/transferência", "transferência
  realizada") no texto — derruba o plano B, porque boleto mandado junto do
  comprovante é conta paga sem baixa. O `PROVA_DE_PAGAMENTO` amplo NÃO é
  usado aqui: "valor pago"/"data do pagamento" estão no histórico de toda
  fatura. Em aberto (já existia): foto + chave Pix no cadastro + NF/OC sai
  Pix APTO, e a foto pode ser o boleto. Testes:
  `tests/test_boleto_em_foto.py`; (c) sem
  boleto anexado a regra "boleto ganha de Pix" não tem premissa — não existe
  boleto para ganhar —, então havendo NF ou OC a linha vira Pix com a chave
  do cadastro, e o aviso "pagar o boleto" só é montado DEPOIS de resolver a
  forma de pagar, senão mandaria pagar um documento que não existe.
  (d) **O boleto pode vir DENTRO da nota** (`linha_em_outro_anexo`, 10/09/2026):
  há fornecedor que junta NF e boleto num PDF só, etiquetado "Nota Fiscal" —
  ou até "Recibo", como o de 10/09 —, e há título com dois PDFs sem etiqueta;
  `escolher_pdf_do_boleto` recusa os dois casos pelo rótulo, como deve, e o
  boleto nunca era lido; a linha caía em "sem forma de pagar" e o título
  vencia (nove títulos de 01 a 10/09/2026). Quando o rótulo não acha boleto,
  o texto dos PDFs do título é varrido com a régua do OCR (DV fechando; entre
  várias, a do valor e, empatando, a do vencimento), e o boleto achado ali
  ganha do Pix como qualquer outro. Vários e nenhum que se decida: não se
  escolhe, e a linha fica na planilha para conferir. Fica de fora o que prova
  pagamento — rótulo "Comprovante" ou texto de comprovante —, porque a linha
  dali é de boleto JÁ PAGO, e pagá-la de novo é pagar em dobro.
  (e) **Pix sem chave com QR Code anexado ENTRA** (`anexo_para_pagar_a_mao`,
  11/09/2026). A guia do cartório e o print da compra de marketplace chegam
  sem chave no cadastro e só com a IMAGEM do QR Code; o ramo do Pix nunca
  olhava anexo, então a linha ia para NÃO ENTRARAM como "sem forma de pagar"
  — o boleto em imagem sempre ficou, e este é o mesmo caso. A linha fica com
  "ATENÇÃO — sem dados de pgto" e a Obs diz em QUAL anexo está o QR.
  Comprovante não conta — pelo rótulo ou pelo texto de quem já pagou —, e a
  remessa continua recusando a linha (`MOTIVO_SEM_CHAVE`): é pagamento à mão.
  **Desde 08/10/2026 o QR é LIDO** (`pagamentos_dia/qr_pix.py`, biblioteca
  `zxing-cpp` no exe — por isso o `motor_minimo` subiu) e o que está acima
  virou o plano B. O dono pediu "sempre ler o QR Code do Pix no boleto e
  trazer ele": `_baixar_textos` lê o QR de TODO anexo baixado (PDF, 3
  primeiras páginas a 200 dpi — a 150 um boleto real não lia —, e toda
  imagem, sem OCR nela; 0,23 s por PDF) e devolve
  `{downloadUrl: [copia-e-cola]}`, que viaja em `Entradas.qr_pix` até
  `montar_registros(qr_pix=…)`. Só passa código que é Pix (GUI
  `br.gov.bcb.pix`), com o CRC16 fechando e que o `regras.PIX_COPIA_COLA`
  reconhece inteiro (senão o HTML copiaria só os dígitos). Quem decide se o
  código é DESTE lançamento é `relatorio.pix_do_qr`: nunca de comprovante
  (rótulo ou texto) nem de aviso "PAGAR PARA"; o valor embutido (campo 54)
  tem de ser o do lançamento — de outro valor vira aviso "não usado" (título
  pago em parte: o QR é do valor cheio); sem valor embutido, só se for o
  ÚNICO código do título; dois do mesmo valor, não escolhe. Três desfechos:
  Pix sem chave paga pelo QR (APTO, com o copia-e-cola); boleto sem linha
  legível paga pelo QR do mesmo documento; e boleto comum segue pelo boleto
  com o QR em `registro["pix_qr"]`, que o HTML mostra num segundo botão
  "Copiar Pix". **Guia da PREFEITURA DE GOIÂNIA sai pelo Pix do QR por
  padrão** (dono, 08/10/2026), fora reembolso ("PAGAR PARA" ou documento que
  declara reembolso): reconhecida pelo favorecido ou pelo nome no QR (campo
  59) — nunca pelo texto do anexo, porque a NFS-e de Goiânia traz "Prefeitura
  de Goiânia" no cabeçalho —, e "Aparecida de Goiânia" é outro município. A
  linha da guia continua sendo a prova do valor e da arrecadação (sem "NF"
  na descrição). A remessa recusa o copia-e-cola (`MOTIVO_COPIA_COLA`): essas
  linhas se pagam pelo HTML. Medido na conferência de 07/10/2026 (offline):
  26 de 26 anexos com QR resolvidos, nenhum casado com valor errado. Na
  janela de confirmação o copia-e-cola aparece curto (quem recebe e valor),
  porque a coluna POR ONDE tem a largura do texto mais comprido.
  **Seis travas da revisão de dinheiro (08/10/2026)**: (1) o Pix do QR do
  boleto e a linha da guia trocada (`registro["linha_da_guia"]`) entram na
  checagem de cobrança repetida do HTML (`chaves_extra`) — a mesma guia como
  Pix num lançamento e boleto no outro bloqueia as duas; (2) o QR também
  some com a régua FORTE de comprovante (`_COMPROVANTE_FORTE`: 2ª via com
  "autenticação eletrônica"); (3) no ramo do boleto o QR só vem do anexo de
  onde saiu a linha, ou, sem linha, do PDF que se ANUNCIA boleto — nunca de
  outro anexo nem do PDF "neutro" único (orçamento com QR estático pagaria
  antes de o boleto chegar); (4) QR sem valor embutido sai "ATENÇÃO — QR
  Code sem valor" (bloqueia o Copiar), salvo guia cuja linha prova o valor;
  (5) no Pix sem chave, nome do QR (campo 59) que não divide uma palavra
  própria com o favorecido (`recebedor_confere`) sai "ATENÇÃO — conferir quem
  recebe o QR", e título com pagamento anterior sai "ATENÇÃO — título já tem
  pagamento" (o QR estático aceita de novo); (6) prefeitura exige
  "PREFEITURA"/"PREF" ou "MUNICIPIO DE GOIANIA" — "MUNICIPAL" solto (mercado,
  câmara, instituto) não é. Na conferência de 07/10 os 4 prints de cartório
  ficaram em ATENÇÃO pela trava (5): o QR é do operador do registro, não do
  cartório do lançamento.
  (f) **A ordem das linhas é (tipo, ordem do sistema invertida)** (dono,
  14/09/2026): Boleto antes de Pix, como sempre, e dentro do tipo o que
  aparece por ÚLTIMO na tela do ERP vem primeiro. `listar_a_pagar`
  reaproveita a URL da tela, e nada no caminho até `montar_registros`
  reordena, então a posição na lista (`registro["ordem"]`) é a ordem que o
  dono vê. Vale para a planilha, o HTML e a sequência dos "seus números".
  (g) **"REEMBOLSO X" no nº do documento não é NF** em nenhuma fonte (o
  fallback do `overview` deixava passar, e a descrição saía "NF REEMBOLSO
  X"), mas continua contando como compra documentada
  (`documento_declara_reembolso`) — senão o título sem boleto deixaria de
  entrar pela chave do cadastro. Sem aviso "PAGAR PARA", essa linha sai
  ATENÇÃO: o dinheiro pode ser de outra pessoa que não o favorecido.
  (h) **Aviso "PAGAR PARA" cuja frase está só no NOME do arquivo** (14/09/2026:
  o texto do PDF era só "PIX: <cpf>" e a chave nunca era lida). A janela
  antiga só abria depois da frase no texto; sem ela, vale só o primeiro item
  logo depois de UM rótulo `PIX:`/`CHAVE PIX:` (com tipo declarado, menos
  CNPJ), só se for CPF, telefone, e-mail ou aleatória, e o texto inteiro é
  recusado se parecer comprovante, nota, DANFE, chave de acesso, recibo ou
  cupom — renomear um desses como aviso não pode pôr a chave da loja no
  reembolso (o revisor-dinheiro provou os três jeitos). Quando o favorecido
  É a pessoa do aviso (nome igual ou começo em fronteira de palavra, e nos
  Contatos com CPF que fecha — Contatos vazio falha FECHADO), o nome completo
  desempata homônimos e a chave do lançamento só CONFIRMA a do aviso ou a do
  cadastro local; sozinha, ela vai para a Obs ("não confirmada… conferir de
  quem é") e a linha sai "ATENÇÃO — sem dados de pgto", que a remessa recusa.
  `PROVA_DE_PAGAMENTO` mora em `regras_pagamento` e o `relatorio` aponta
  para o mesmo objeto. Texto lido por OCR não abre o caminho sem a frase, e
  `classificar_anexos` testa "pagar para" ANTES de "autorizado": o aviso diz
  para quem o dinheiro vai, a autorização só autoriza.
  (i) **"Nem chave Pix" não pode ser dito quando HÁ chave Pix** (dono,
  22/09/2026, na janela "Confirmar o que entra"). Título com
  `tradePayablePaymentMethod = "Boleto"`, sem boleto anexado e sem NF/OC que
  documente a compra cai no `MOTIVO_SEM_PAGAR` genérico ("nem boleto
  anexado, nem chave Pix") mesmo quando o cadastro TEM uma chave Pix — ela só
  não é usada porque, sem NF/OC, "boleto ganha de Pix" não tem uma compra
  documentada para aceitar o Pix no lugar (item (c) acima). O motivo genérico
  contradizia o próprio aviso "Cadastro tem Pix (…), mas o título veio com
  BOLETO" que a MESMA linha mostra, e foi essa contradição — chave dita
  inexistente ao lado de chave citada — que confundiu quem conferia.
  `pix_sem_documento` (calculado no `else` do ramo Boleto, quando nem `onde`
  nem `pdf` existem) diz se a chave existe e só falta o documento; ali
  `regras.motivo_omissao` devolve `MOTIVO_SEM_PAGAR_PIX_SEM_DOCUMENTO`
  ("…há chave Pix no cadastro, mas falta NF ou OC…") em vez do genérico. Sem
  cadastro (`pago_para` vazio) ou com texto sem cara de chave, continua o
  motivo antigo — a mentira estava em negar uma chave que existe, não em
  dizer que ela falta quando falta mesmo.
  (j) **Regras do dono de 14/10/2026** (`tests/test_regras_14_10.py`).
  **Sem anexo, sem pagamento**: título a pagar sem arquivo nenhum vai para
  NÃO ENTRARAM com `regras.MOTIVO_SEM_ANEXO`, logo depois do "não
  confirmado" e antes de `motivo_omissao` — a chave Pix do cadastro não
  basta, e o "ATENÇÃO — sem anexo" vermelho só custava conferência.
  **`cnpj_livre`** no `regras_fornecedor.json`: fornecedor que vende por dois
  CNPJs (distribuidora e atacadista do mesmo grupo) e tem um só no cadastro
  não é cruzado por CNPJ — nem pela chave de acesso (`conferir_documento(
  cruzar_cnpj=False)`) nem pelo texto da nota. **A chave Pix da observação**
  paga o título de boleto que não tem boleto nem chave no cadastro, havendo
  OC/NF (o título desmembrado em dois destinos, cada um com "PAGAR PARA
  <empresa> PIX: …" ou "REEMBOLSAR <pessoa> PIX: …" na observação): sai Pix,
  em "ATENÇÃO — pagar à mão", porque a observação manda pagar outra pessoa.
  **`registro["reembolso_para"]`** guarda para quem vai o reembolso, pelo
  nome escrito (aviso "PAGAR PARA", "REEMBOLSO X" no documento ou
  "REEMBOLSAR/PAGAR PARA X" na observação). É o que o botão do HTML usa:
  ele PERGUNTA "Incluir reembolso para <nomes do confirmar_antes.json>?"
  (só na Remessa/Retorno; na "Pagamentos do dia" a pergunta virou a caixa
  do cartão 2 desde 28/10/2026, ver `arquitetura-tela-do-dia.md`) e,
  no "Não", `html_pagamentos.tirar_reembolsos` tira as linhas dessas pessoas
  dos DOIS HTMLs (no de PF, pelo "REEMBOLSO X" do nº do documento). O
  `self.resultado` não é tocado: planilha e remessa seguem com o que o passo
  2 confirmou. Casar o nome é por palavras do começo (`e_reembolso_de`:
  "FULANO" casa com "FULANO SILVA"; "FULANA" não). **QR estilizado** (print
  de cartório: módulos redondos, logotipo, 200 px, sem margem): quando a
  FOTO não lê, `qr_pix._variantes` tenta ampliar até `LADO_MINIMO` sem
  suavizar e binarizar no `LIMIAR` — só volta código que passa no CRC.
  `recebedor_confere` aceita nome IGUAL mesmo curto (sigla de 3 letras no QR
  e no favorecido saía "conferir quem recebe").
  (k) **Pedidos do dono de 22/10/2026** (`tests/test_reembolso_socio_e_autorizado.py`),
  os dois em falha FECHADA e só sem boleto anexado. **Reembolso de sócio**:
  "REEMBOLSO <pessoa>" no documento, com a pessoa no `pix_reembolso.json`
  (`reembolso.socio_do_documento`: todas as palavras da entrada — duas ou
  mais — aparecem, na ordem, no nome do documento, e com UMA entrada; chave de pessoa, CPF fechando o DV; documento = o cadastrado ou a
  própria chave CPF, e os dois têm de ser o mesmo) sai Pix pela chave dela,
  "APTO* (reembolso)", Obs "reembolso a <pessoa> — chave do cadastro", e o
  segmento B declara a pessoa (`reembolso=True`, desmarcado na remessa). Fora
  do cadastro, continua "ATENÇÃO — documento declara reembolso".
  **Pagamento autorizado**: anexo cujo nome ou texto diz "PAGAMENTO
  AUTORIZADO" (a frase inteira, sem acento nem caixa — "OC AUTORIZADA" e
  "AUTORIZAÇÃO DE FORNECIMENTO" não; `eh_autorizacao`; nunca boleto, nota,
  comprovante ou "PAGAR PARA") não é boleto — era o PDF "neutro" único e
  virava "Boleto em imagem". Sem boleto nos OUTROS anexos (nem anunciado, nem
  linha digitável válida em PDF, nem o achado dentro da NF por
  `linha_em_outro_anexo`, que ganha sempre), com todos os outros anexos LIDOS
  com certeza (`_lido_com_certeza`: imagem, PDF sem texto e PDF lido só pelo
  OCR seguram a autorização — podem ser o boleto que não fechou) e com chave
  inequívoca em `paidToBankAccount` (`chave_dos_dados_bancarios`: UMA chave só,
  `chave_unica_da_observacao`, tipo conhecido, DV fechando), paga por ela, Obs
  "pagamento autorizado (anexo) — Pix dos dados bancários do lançamento".
  `"pix_dos_dados_bancarios": true` no `regras_fornecedor.json` faz o mesmo
  para o favorecido sem o anexo, com as MESMAS travas (revisão de dinheiro de
  22/10/2026, A1/A2/A6). Vale para a Remessa/Retorno igual: é o mesmo
  `montar_registros`.
  **Boleto escaneado de nome neutro** (re-revisão de dinheiro, 22/10/2026):
  `escolher_pdf_do_boleto` escolhe primeiro entre `_pdfs_neutros`, que tira
  também a autorização (`eh_autorizacao`, pelo rótulo) e o nome que COMEÇA
  pela sigla da nota (`_NOME_COMECA_COM_NF`: "NF 1234", "NF-1234", "NFE…" —
  só aqui, não no `_NAO_E_BOLETO`, para "NF 5909 - boleto" continuar boleto);
  sem nenhum ali, vale a régua antiga (o PDF único continua o do boleto). E o
  Pix do cadastro "sem boleto anexado" exige todo PDF que pode esconder
  boleto (`_neutros_nao_lidos`: régua antiga menos a autorização) LIDO com
  certeza; senão fica sem dado de pagamento, "ATENÇÃO — sem dados de pgto",
  Obs "anexo não lido — pode ser boleto: …". Antes, autorização ou "NF 1234"
  + scan davam Pix APTO e marcado na remessa, com o boleto em aberto.
  **Quadra e lote do anexo** (`_conferir_endereco`, dono, 28/10/2026: "para
  não pagarmos nada errado"). O texto é normalizado antes (QUADRA/Q./QDA →
  QD; LOTE(S)/LT./L. depois de quadra → LT; "QD129LT71" descolado), o número
  aceita letra ("71A", "71-A") e zero à esquerda some ("007" = "7"), e a lista
  de lotes abre ("LT 10, 11 e 12", "10/11", "10-11", "LOTES 71A, 71B").
  Antes "LT 71A" não era lido e o anexo de OUTRO lote da mesma quadra saía
  "endereço ✓ (QD 129)". Hoje: ✓ com a quadra e um lote do lançamento
  ("; falta LT …" no rateio); **DIVERGE** (ATENÇÃO) só quando o anexo afirma
  outro par quadra+lote (mesma linha, perto) na quadra do lançamento e nenhum
  lote dele aparece — como AVISO "⚠ LOTE DIFERENTE", sem bloquear (o endereço
  da sede no boleto daria o mesmo par);
  "?" para lote não achado, quadra não achada ou lote parecido ("7" × "7A",
  o OCR come a letra). Só os ANEXOS provam: a observação do lançamento não
  conta (`provas`). Testes: `tests/test_endereco_lote.py`.
  Desde 09/11/2026 a letra também vem separada por UM espaço ("QD 26 A LT
  11"), só quando fecha o número (depois dela: fim de linha, pontuação ou
  QD/LT/CASA/CS) e nunca "E" — "LT 11 A 15" e "QD 5 E LT 7" não mudam.
  **Autenticação do boleto** (`conferir_beneficiario_do_boleto`, dono,
  09/11/2026): o CNPJ de quem recebe no boleto que deu a linha digitável
  (beneficiário/cedente, ou sacador/avalista quando há intermediário;
  `cnpjs_do_beneficiario`, sem o do banco nem o do pagador) tem de ser o do
  emitente da NF anexada (chave de acesso ou texto) ou o do cadastro
  (Contatos ou chave Pix CNPJ). "beneficiário ✓ (= NF e cadastro)", "✓
  (filial)" pela raiz, e "BENEFICIÁRIO DIVERGE" vira "ATENÇÃO — boleto de
  outra empresa". Sem CNPJ legível no boleto ou sem referência, nada é dito;
  `cnpj_livre` pula; `beneficiarios_aceitos` (CNPJ ou raiz, no
  regras_fornecedor.json) aceita a empresa do grupo ou a securitizadora sem
  desligar a conferência. Medido em 09/11/2026 em 1.218 boletos de 3 meses:
  885 ✓, 4 filial, 48 divergem (44 de dois fornecedores conhecidos), 281 sem
  CNPJ no bloco (200 da concessionária de energia). Limite: boleto no MESMO PDF da nota tem os dois CNPJs no
  texto e passa. Testes: `tests/test_beneficiario_do_boleto.py`.
  (l) **Valor de outro momento** (dono, 06/11/2026, caso de 05/11:
  títulos da semana anterior recriados às 15:29 e corrigidos às 15:34; a
  leitura pegou o valor antigo na lista e o recibo novo nos anexos, e a
  linha saiu "valor ?" e APTO). Duas travas.
  **`_valor_unico_diferente`**: quando o valor do lançamento não aparece e
  os anexos juntos trazem UM único valor em dinheiro, diferente dele, sai
  "VALOR DIVERGE: anexo R$ x × lançamento R$ y" e a linha vira "ATENÇÃO —
  documento não bate". Só em título de UMA parcela confirmada
  (`numberOfFinancingInstallments` 1; sem o campo, não acusa) e nunca em
  boleto (rótulo, nome ou linha digitável com DV — lá vale o código de
  barras); título pago em parte aceita também o total. Medido em 398 títulos
  reais de 09/10 a 06/11/2026 com texto no anexo: 16 chegam à regra, 16
  batem, nenhum barrado; o recibo real do caso de 05/11 é barrado. Ler o
  "valor total" rotulado foi descartado: barraria dois DARFs pagos certos.
  **`leitura_do_dia.alterados_durante_a_leitura`**: a lista é relida no FIM
  da leitura dos anexos; o lançamento que mudou (valor, vencimento, conta,
  dados de pagamento, descrição) vem na versão de agora e sai
  `STATUS_ALTERADO_NA_LEITURA`, e o que saiu do período fica de fora com
  aviso; o criado no meio não entra (não teve anexo lido) e vira aviso
  "busque de novo". A comparação é sobre a lista INTEIRA e é ela que passa a
  valer em `leitura.lancamentos` (o HTML de pessoa física e a Remessa usam
  essa lista). Erro na releitura propaga, como o da primeira lista. Só a aba
  "Pagamentos do dia" relê; a Remessa/Retorno herda a marca pelo
  `receber_apuracao` (`self.alterados_na_leitura`, zerada pela busca dela) e
  a passa nas Entradas que ela mesma monta. Testes:
  `tests/test_valor_e_releitura.py`.
  (m) **Apólice de seguro: o valor é o PRÊMIO TOTAL** (dono, 25/11/2026,
  `premio_da_apolice` + `_conferir_premio`, antes da régua `_valor_nos_textos`).
  A apólice tem dezenas de valores, e "o número aparece em algum lugar" deu
  "valor ✓" a um reembolso RCPM lançado pelo prêmio LÍQUIDO. Anexo que diz
  "apólice" e tem prêmio total legível ("Prêmio Total: R$ x", ou a última
  quantia em R$ da linha abaixo do cabeçalho do demonstrativo) prova o valor
  SÓ por ele: igual ao lançamento (ou total pago + o que falta) = "valor ✓
  (prêmio total da apólice)"; igual a uma linha da tabela "PARC. VALOR VENC."
  de prêmio parcelado = "valor ✓ (parcela do prêmio da apólice)"; outro =
  "VALOR DIVERGE: prêmio total da apólice …". Tabela de parcelas que não soma o
  total = leiaute desconhecido, nada se afirma. Acusa só com título de UMA
  parcela confirmada ou com a tabela de parcelas: o seguro de obra em 4 vezes
  traz só o total e o lançamento é a parcela (aí vale a regra de sempre).
  Medido em 25/11/2026: 29 RCPM de set–nov, 25 ✓ e 4 divergências reais (uma
  pelo líquido, duas por centavos, uma de R$ 2.151,26 × R$ 1.309,51); 9
  lançamentos de outros seguros, nenhum alarme. Testes:
  `tests/test_premio_da_apolice.py`.
- `pagamentos_dia/regras_pagamento.py` — quem NÃO entra na planilha, e por quê.
  Os CRITÉRIOS moram aqui; os NOMES (fornecedor que só recebe por reembolso,
  pessoa cujo pagamento é confirmado antes) ficam em `regras_fornecedor.json` e
  `confirmar_antes.json`, ao lado do exe e fora do repo — como o
  `pix_reembolso.json`. Cadastro ausente ou ilegível não vira erro: o app roda
  igual, só sem as regras. O sufixo `_pagamento` no nome do módulo é
  obrigatório: `aportes/regras.py` já existe, nome de módulo é global no
  sys.path e `pagamentos_dia` entra ANTES de `aportes` — um `regras.py` aqui
  sequestraria o import da aba Aportes (a mesma armadilha do `extratos_sicoob`).
  **`so_com_reembolso` pede a INFORMAÇÃO de reembolso, não um anexo qualquer**
  (dono, 12/11/2026: a vidraçaria entrou no dia com boleto em imagem e sem
  aviso). `motivo_omissao(tem_reembolso=)` recebe do `montar_registros` se há
  aviso "PAGAR PARA", sócio do cadastro, "REEMBOLSO X" no documento ou
  "REEMBOLSAR/PAGAR PARA X" na observação; sem o argumento vale o anexo, como
  antes. Entrando, o `reembolso_para` vem preenchido, e a caixa de reembolso do
  dia (`tela_do_dia.geracao.sem_reembolsos`) a tira quando desligada.
  **O boleto manda no valor.** "R$ 1,00 é marcador de recorrência" vale só
  enquanto nada prova o contrário: havendo código de barras anexado (que é
  conferido por DV e carrega o valor em centavos), quem erra é o LANÇAMENTO, e
  a linha entra com "ATENÇÃO — valor do boleto diverge" em vez de sumir. Sem
  essa ressalva a regra apagava, no arquivo de 08 a 10/08/2026, exatamente uma
  linha — uma conta da Equatorial lançada como R$ 1,00 cujo boleto dizia
  R$ 56,24 — e ninguém sentiria falta antes do vencimento.
  **O tipo da chave Pix não se chuta** (`tipo_de_chave_pix`). O ERP não tem o
  campo: a chave chega dentro de texto livre (`paidToBankAccount`, e o mesmo
  texto no `bankAccount` do cadastro). Medido nos 116 lançamentos com o campo
  preenchido no período, 75 DECLARAM o tipo por escrito ("PIX CNPJ" 65 vezes,
  "PIX CELULAR" 7, "PIX CPF" 3) — é dali que ele sai, e só depois do formato
  inequívoco (o "@", o UUID, a pontuação de CNPJ ou de CPF). **Onze dígitos
  crus devolvem ""**: CPF e celular têm os dois onze, e a planilha prefere
  perguntar a escolher para quem o dinheiro vai. É também o dado que falta
  para montar o segmento B de uma remessa CNAB.
- `pagamentos_dia/ocr_boleto.py` — linha digitável de boleto que veio como
  IMAGEM, e a desconfiança que ela exige. **Texto de OCR nunca passa pelo
  extrator solto**: um `8` lido como `B` paga a conta de outra pessoa sem erro
  na tela e sem volta, então a linha só é aceita depois de (1) fechar os
  dígitos verificadores e (2) codificar o MESMO valor do lançamento. Reprovou,
  volta a ser "preencher manual" — recusar leitura duvidosa é a única falha
  aceitável aqui. Módulo 11 da ficha de arrecadação: só resto 0 e 1 zeram o
  DV; **resto 10 dá DV 1**, e não 0 (conferido contra guias reais de IPTU/ISS
  de Goiânia, onde dois de oito blocos caem nesse resto — zerar os dois casos,
  como o DV geral do boleto bancário faz, reprovava guia legítima).
- `pagamentos_dia/remessa_dia.py` — a regra do passo 3, **sem tela**: quem pode
  sair na remessa e como o arquivo é montado. **Impedimento ≠ desmarcado.**
  Desmarcar é escolha de quem confere; impedido é o que não *pode* sair, e nem
  aparece marcável: observação que manda pagar outra pessoa, pagamento parcial
  como boleto, linha digitável que não fecha nos DVs, e Pix sem o CPF/CNPJ do
  favorecido. **O Pix vale para qualquer tipo de chave**, e quem paga isso é o
  **cadastro de Contatos** (`mc_api.listar_participantes`): os campos
  07.3B/08.3B do segmento B exigem o documento de quem recebe, o lançamento só
  traz o nome (`paidTo`) e nem o id do participante. A ligação é pelo NOME —
  medido em 13/08/2026 sobre 300 lançamentos e 455 participantes: 296 casaram
  e **todos tinham documento**; as 4 sobras eram `paidTo` = "-".
  Duas travas nasceram daí: **nome ambíguo** (dois participantes, documentos
  diferentes) sai do mapa, porque escolher um é pagar com o documento de
  outro; e **onze dígitos crus** só viram chave CPF quando batem com o
  documento DO CADASTRO — se o desempate aceitasse o documento já resolvido,
  ele viria da própria chave e confirmaria a si mesmo.
  O mapa conta-do-ERP → empresa vem do `contas_mc.json` que já existia; um mapa
  a mais seria uma divergência a mais esperando acontecer.
  **`ocr_boleto.codigo_de_barras`** converte a linha digitável (47/48) no código
  de barras (44) que o segmento J exige — e devolve "" para linha cujos DVs não
  fecham, porque a linha pode ter vindo de OCR.
  **`resolver_pagador` lê o convênio da CONTA, e recusa sem herdar.** A
  checagem vem DEPOIS de a conta estar escolhida — antes dela não há conta
  para perguntar —, e não existe `or empresa.convenio`: herdar faria uma
  subconta ainda não aderida sair com o número da principal, que é o campo
  07.0 do header e o nome da sequência do NSA. Conta sem convênio para
  sozinha, com `MOTIVO_SEM_CONVENIO`, e a irmã que já aderiu segue.
  **`_e_sicoob(banco)` aceita `SICOOB`, `756` e `0756`** — o precedente é o
  `nuvem/cadastro._e_inter`, que aceita nome ou código "porque o cadastro tem
  os dois jeitos". Enquanto a comparação era `!= "SICOOB"`, a conta cadastrada
  por código levava `MOTIVO_FORA_SICOOB`: "esta conta é de outro banco" para
  uma conta que É do Sicoob, que é a pior espécie de recado — manda conferir a
  coisa errada. Ela passa a gerar, e o dado torto continua sendo AVISO na
  prontidão, porque é esse campo cru que nomeia o extrato do Relatório Mensal
  (`202607 756 MAIS CONTROLE.pdf`).
  **A prontidão do cadastro (`Conferencia`, `conferir_conta`, `prontidao`)
  mora aqui, e não em `sicoob_contas.impedimentos()`.** Duas razões, e as duas
  são de escopo: aquela função barra o LOTE da aba Extratos — parar 17 contas
  em 12 empresas porque uma está sem convênio é exatamente o dia que este
  código veio devolver —, e ela não conhece o `contas_mc.json`, que é onde
  começa a pergunta ("de que empresa é esta conta do ERP?"). O que ela julga é
  o cadastro do Sicoob sozinho; o que a remessa precisa é dos dois mapas de uma
  vez.
  **`conferir_conta` junta TODOS os problemas; `resolver_pagador` para no
  primeiro** — e a diferença é o motivo de as duas existirem. Quem GERA precisa
  de um veredito ("sai ou não sai"); quem CORRIGE precisa da lista, porque
  descobrir a agência hoje, o convênio amanhã e o CNPJ depois de amanhã é o
  mesmo dia parado três vezes. São dez conferências, na ordem em que o ARQUIVO
  precisaria: banco vazio (falta) ou escrito por código (aviso), a empresa no
  `contas_sicoob.json`, a conta na pasta (com o `sufixo` desempatando), agência
  de 4–5 dígitos, conta COM dígito verificador, **o CNPJ do pagador conferido
  por DV** (`regras_pagamento.documento_valido`, que reexporta o
  `cnab240.dominios` — ninguém conferia o documento de quem PAGA antes do
  validador, e foi um CPF de preenchimento do favorecido que devolveu a remessa
  de 20/08/2026), razão social vazia (aviso: o header cai para o nome de pasta,
  cortado nas 30 posições do campo 13.0), o convênio, e a duplicidade entre
  contas — mesmo convênio, ou mesma agência+conta, é falta nas DUAS, porque não
  há como saber qual delas está errada. Conta de OUTRO banco não entra na
  lista: não é pendência, é conta que não faz remessa CNAB, e uma lista que
  carrega dez contas do Inter para sempre é uma lista que ninguém lê.
  **As duas concordam POR TESTE, e não por disciplina.** `resolver_pagador`
  não tem régua própria: depois das duas perguntas que decidem se a conta
  ENTRA na prontidão (banco vazio, banco de outro banco) ele devolve a PRIMEIRA
  falta da `Conferencia` daquela conta. Duas listas de checagens se separam sem
  ninguém perceber — a tabela diria "pronta" e o botão recusaria, ou, pior, a
  tabela diria "falta" e o arquivo sairia assim mesmo —, e quem impede a volta
  é `test_a_prontidao_e_o_resolver_pagador_concordam`, que roda um cadastro com
  uma conta de cada defeito e exige `c.pronta ⟺ resolver_pagador(...)` devolver
  pagador.
  **`contas_sem_remessa(preparado, gerados)`** é a aritmética do cartão
  "Contas sem remessa" do Início, tirada de dentro do frame para poder ser
  testada — ver o achado K em `pagamentos_frame.py`.
  **`diagnostico_documentos`** existe para fechar a lacuna do Pix: varre o
  `overview` que o "1. Buscar" já trouxe e diz ONDE há CPF/CNPJ válido, sem
  imprimir documento nenhum — só caminho, contagem e **valores distintos**. É o
  "distintos" que separa o fornecedor (um por lançamento) da própria empresa (o
  mesmo em todos). Os DVs são conferidos: sem eles todo celular de onze dígitos
  viraria "CPF encontrado", a mesma armadilha do `tipo_de_chave_pix`. Um campo
  que aparece em 1% dos lançamentos é acaso (dois DVs fechando por sorte), não
  achado — daí a contagem estar no relatório.
  **`nome_do_arquivo` leva agência-conta desde 04/09/2026** (`REM_<EMPRESA>_
  <AG>-<CONTA>_<NSA>.REM`): o convênio do Sicoob é POR CONTA CORRENTE, o NSA
  recomeça em cada uma, e sem a agência-conta no nome uma holding com várias
  subcontas gerava o mesmo nome em pastas diferentes — a pasta separa, mas o
  arrasto para o SicoobNet mostra só o nome.
  **`MOTIVO_CNPJ` diz os DOIS casos desde 04/09/2026** ("o CNPJ da empresa está
  vazio ou não fecha no dígito verificador"), porque a checagem é uma só:
  `documento_valido` recusa o campo em branco pelo mesmo caminho que recusa o
  DV torto, e o cadastro sem CNPJ é o caso comum (conta nova, empresa
  recém-criada no painel). Mandar conferir o dígito verificador de um campo
  vazio é perder a tarde no lugar errado.
- `pagamentos_dia/painel_dia.py` — **a visão do DIA e as duas transições que o
  app não expunha**, puro e sem tela (04/09/2026). Com uma conta, a pergunta do
  dia é "quem foi pago", e quem responde é a janela do retorno, pagamento a
  pagamento. Com dezoito, ela vira **"qual conta ainda não fechou"** — e a
  resposta não está em coluna nenhuma: sai do cruzamento de `remessa.estado`
  com o `remessa_item.retorno_estado` que o retorno grava. `linhas_do_dia`
  recebe a forma que `Registro.remessas_do_dia` devolve e conta
  pago/aguardando/rejeitado/sem resposta por item, somando o `valor` em
  Decimal; `situacao` devolve `(tag, frase)` para as seis situações — gerada,
  enviada sem retorno, aguardando assinatura, rejeitada, paga e descartada.
  Duas ordens que não são a da leitura: **descartada vem antes de tudo** (a
  remessa saiu de conta, e o que os itens dela dizem já não pesa) e
  **rejeitado ganha de pendente**, como em `_situacao_do_retorno` — um item
  recusado é o que faz alguém abrir o detalhe hoje.
  **Por que ele precisou existir**: `Registro.marcar` está no código desde
  17/08/2026 e nenhuma tela o chamava. Toda remessa ficava `gerado` até alguém
  ler o retorno, então a que NUNCA subiu ao SicoobNet era indistinguível da que
  subiu — e, pior, o pagamento de uma remessa que jamais foi ao banco ficava
  bloqueado **para sempre**: `remessa_dia._ja_enviado` só enxerga item de
  remessa VIVA, e só `descartado` sai de `ESTADOS_VIVOS`. Arquivo gerado por
  engano, recusado na subida ou substituído por outro continuava segurando os
  seus pagamentos, e a única saída era mexer no banco pelo painel do Supabase.
  **As duas regras de transição, que são de dinheiro e por isso moram aqui e
  não no frame** (o que só se testa abrindo janela não se testa):
  `pode_marcar_enviada` só de `gerado` — de qualquer outro estado a marca não
  acrescenta nada e pode TIRAR, porque sobre uma remessa `processado` ela
  apagaria o desfecho que o retorno gravou e a conta voltaria à lista do que
  falta acompanhar com o dinheiro já pago; e `pode_descartar`, que recusa em
  dois casos. **Nunca com item PAGO**: descartar devolve TODOS os pagamentos da
  remessa à fila da geração seguinte, com NSA novo e nenhum alarme, e numa
  remessa em que o banco já pagou alguém isso é autorizar o mesmo dinheiro a
  sair duas vezes — um item pago no meio de vinte rejeitados basta para a
  resposta ser não, e o certo ali é reenviar o que faltou numa remessa nova.
  **Nunca sem motivo por escrito** (≥ 5 caracteres), pela regra do
  `ajustar_nsa`: o histórico é append-only, e uma remessa `descartado` sem uma
  linha dizendo por quê é um furo na sequência de NSA que ninguém explica meses
  depois. `motivo=None` pergunta só pelas travas de estado — é o que o BOTÃO
  usa para saber se habilita; com o texto, o motivo entra na conferência.
  `observacao_do_descarte` monta a frase que vai para a coluna `observacao`,
  uma só para a nuvem e para o espelho local: escrita duas vezes, comparar os
  dois registros passaria a exigir traduzir um texto no outro.
- `pagamentos_dia/pagamentos_frame.py` — aba Pagamentos do Dia, em 3 passos
  (Buscar / Gerar planilha / Gerar remessa). **O passo 3 não passa pelo
  `anx.submeter`**: não há navegador nem ERP nele — a remessa sai do
  `self.resultado` que o passo 2 deixou em memória, e escrever texto local não
  justifica ocupar a sessão que só aceita um por vez. **Reserva o NSA, valida,
  grava e registra — nessa ordem.** Arquivo reprovado não é escrito, mas o NSA
  já foi reservado e fica **queimado**: o número entra no CONTEÚDO do arquivo
  (o G018 do header, que é o que o validador confere), então não há como
  validar antes sem validar um arquivo sem número, e espiar aqui para reservar
  depois abriria a janela em que a outra máquina pega o mesmo. É o lado certo
  de errar — pular número é inofensivo, repetir pode ser pagamento em dobro.
  O número queimado **não deixa rastro**: `alocar_nsa` só empurra o
  `remessa_contador` da nuvem, o `remessas.json` só aprende um NSA quando
  `registrar` é chamado, e `remessa_ajuste`/`ajustes` guardam só a correção
  manual do contador (`ajustar_nsa`, que exige motivo por escrito). O furo
  aparece como número faltando na sequência, e ninguém o explica por escrito.
  Compartilha navegador e thread do Anexar. O passo separado
  existe porque quem confere quer VER a lista de contas antes de gerar, e cada
  rodada custa uma sessão do ERP (que só aceita uma por usuário). Contas
  "APENAS LANÇAMENTO/AJUSTE" aparecem desmarcadas, não escondidas. As chaves
  Pix dos avisos "PAGAR PARA" ficam em `pix_reembolso.json` ao lado do exe —
  é CPF de gente, não entra no repositório.
  **O passo 2 tem DUAS fases desde 14/09/2026** (pedido do dono: "trazer as
  análises do Gerar Remessa para o Gerar Planilha, e os lançamentos que não
  estão aptos" — pagamentos quase ficaram de fora porque a janela não os
  mostrava). Até ali a janela "Confirmar o que entra" abria ANTES do worker,
  sem ter lido anexo nenhum: dizia "BOLETO sem código de barras" para o
  boleto que estava dentro da NF e nunca mostrava quem ia para NÃO ENTRARAM.
  Hoje o clique em "Gerar a planilha" (e o "Gerar remessa" sem planilha em
  memória) manda o worker do navegador ler os anexos e rodar
  `montar_registros` SEM filtro, guardando as entradas
  (`confirmacao.Entradas`), e rodar `confirmacao.analisar_remessa`
  (`remessa_dia.preparar` + `resolver_pagador`, só leitura). Só então a
  janela abre, com a leitura real: por conta, ENTRAM (marcáveis, POR ONDE do
  registro e SITUAÇÃO da planilha + da remessa) e NÃO APTOS (sem marca, em
  vermelho, com o motivo e o `paidToBankAccount` para corrigir no ERP).
  Confirmar remonta SEM rede (`Entradas.remontar` com os desmarcados) e grava
  o xlsx na thread da interface; Cancelar não grava e não troca
  `self.resultado` — apuração não confirmada nunca chega à remessa nem ao
  HTML. **O preço, aceito**: a regra antiga "quem cancela não consome a sessão
  do ERP" deixou de valer neste passo, porque a leitura tem de vir antes.
  Duas decisões da análise: "já saiu em remessa?" é perguntado EM LOTE
  (`confirmacao.HistoricoPreCarregado` sobre `Registro.envios_em_lote`,
  poucas consultas `in.(…)`), e qualquer chave fora do lote ou lote que
  falhe cai no um-a-um de sempre — nunca responde "não saiu" sem ter
  perguntado; o "Gerar remessa" continua com o histórico real. E conta de
  OUTRO BANCO não é pendência: a linha só fica âmbar por status ATENÇÃO ou
  por impedimento que interessa a quem paga à mão
  (`confirmacao.MOTIVOS_DE_QUEM_PAGA_A_MAO`). Sem registro de remessas ou sem
  cadastro de contas a janela abre igual, com um aviso no topo. Cinco
  travas que a revisão de dinheiro cobrou: o "já saiu na remessa nº…" pinta
  âmbar em TODO ramo (inclusive conta do Inter, onde o HTML é o único
  caminho e não consulta histórico); a linha já enviada nasce DESMARCADA, e
  só nasce marcada quando o RETORNO DO ITEM diz "rejeitado" — remessa
  rejeitada é sobre algum item, e o item sem ocorrência no arquivo do banco
  não grava `retorno_estado`; se o registro cai no meio da análise, o que o
  lote já respondeu fica, e a linha não conferida diz "não conferi se já saiu
  em remessa" em âmbar — nunca verde por falta de pergunta; o reembolso
  mostra em QUEM RECEBE a pessoa do aviso "(reembolso de <favorecido>)"; e
  Parar durante a leitura não abre a janela (leitura pela metade transforma o
  boleto dentro da NF em Pix do cadastro), enquanto anexo que não baixou vira
  "ATENÇÃO — anexo não lido" NA LINHA, além do aviso no topo. O período da
  planilha é o do "1. Buscar", não o da tela no clique, e busca interrompida
  não gera nada. **O "já saiu?" do registro usa `remessa!inner(...)`**
  (14/09/2026, `nuvem/registro.py`): sem o `!inner` o item de maior id era
  escolhido antes de o filtro de estado valer, e um reenvio numa remessa
  DESCARTADA escondia o envio antigo numa remessa VIVA — o boleto voltava
  marcável no "Gerar remessa". A sintaxe foi conferida contra o PostgREST
  real (passa do parse e esbarra na permissão de anon, como a consulta
  antiga).
  Anexo que é foto era lido por OCR só quando era aviso "PAGAR PARA"; desde
  26/11/2026 toda foto tem o texto lido (`OCR_DAS_FOTOS`, ver o fim deste
  arquivo).
  **As duas listas de conferência são UMA tabela cada (11/09/2026).** A
  confirmação "Lançamentos do dia" (`_janela_confirmar`) e a conferência da
  remessa (`_janela_remessa`) eram um bloco de widgets por lançamento dentro
  de um Canvas rolável, o mesmo desenho que travava a janela de dúvidas do
  Anexar: medido com a janela fora da tela e dados fictícios, 300 lançamentos
  davam 2.802 e 3.589 widgets, 5,4 s e 6,5 s antes de a janela aparecer — e
  a rolagem ainda arrastava essas janelas nativas todas. Hoje cada uma é um
  `Treeview`, os mesmos widgets com 3 ou 300 linhas. O que o Treeview não
  faz foi resolvido assim: a marca é o símbolo ☑/☐ da primeira coluna
  (clique nela ou Espaço — na confirmação várias linhas de uma vez, na
  remessa uma por vez, de propósito, para um "já saiu na remessa nº…" nunca
  ir junto sem ser lido); a conta é uma linha em negrito em cima das suas
  (por isso a tabela não ordena pelo cabeçalho); a coluna POR ONDE tem a
  largura mínima MEDIDA no texto mais comprido, pelo `font measure` do Tcl,
  porque o Treeview corta sem aviso e ali mora a linha digitável; e a linha
  selecionada se repete embaixo, inteira, com o destino em fonte de largura
  fixa. O reembolso e o reenvio, que moravam na 2ª e na 3ª altura da célula,
  sobem para a SITUAÇÃO. A regra saiu da tela e tem teste
  (`tests/test_listas_de_conferencia.py`): `grupos_da_confirmacao`,
  `situacao_da_linha`, `estado_na_tela`, `resumo` e `nao_confirmados` na
  `pagamentos_dia/confirmacao.py`, pura, com `tests/test_confirmacao.py`;
  `nsa_previstos`, `resumo_da_conferencia` e `aplicar_marcas` no
  `remessa_dia`. A janela de contas novas da abertura
  (`nuvem/contas_novas_dialogo.py`) virou lista + editor pelo mesmo motivo:
  21 contas custavam 2,2 s. **Lista que cresce com o dado é UMA Treeview,
  nunca N widgets num Canvas** — as listas de contas desta aba e do
  Relatório Mensal ficaram no Canvas porque medem 0,1 s com 40 contas.
  **"Contas prontas para remessa" é UMA LINHA no cartão e a TABELA numa
  janela — e quem decidiu isso foi a régua do Registro.** O PR #55 pôs aqui um
  cartão com `Treeview` de oito linhas, e ele empurrou o Registro para fora da
  janela: `tests/test_registro_visivel.py` ficou vermelho na `main` em três
  casos, com o campo em 1,4 linha (48 px) a 1,25x e o cabeçalho da aba parando
  ABAIXO dele. A causa não é o cartão ser feio, é aritmética de altura: o
  Registro era o último a ser empacotado nas onze telas, então ficava com a
  SOBRA (desde 11/09 ele fica preso no pé e quem cede é a `AreaRolavel`), e o
  teste cobra que ele mostre ao menos quatro linhas legíveis a 1,0x e a 1,25x. MEDIDO na moldura do teste (1920x1040), acima desse piso sobram
  **103 px** para este cartão, e a tabela custava 149. Daí a forma de hoje, e
  as duas consequências que não são estilo: a lista inteira mudou-se para a
  janela do "Ver detalhes" (`tk.Toplevel` modal, como as outras da aba), que é
  onde ela pertence — quem a lê está indo ao painel do Supabase corrigir
  cadastro, o que acontece raramente, enquanto o Registro é lido em toda
  rodada; e **o cartão ficou SEM cabeçalho**, porque um `Cartao` titulado custa
  120 px só de moldura, título e filete, contra os 103 disponíveis — caberia a
  moldura e não o que ela emoldura. Sem ele são 88 px, e quem nomeia o assunto
  passa a ser a própria frase, que diz "prontas para remessa" nos quatro
  estados (`resumo_da_prontidao`, função de módulo pelo mesmo motivo de
  `remessa_dia.contas_sem_remessa`: dentro do frame só se testaria abrindo
  janela). A pílula é `widgets.Pilula`: `ok` quando não sobra pendência,
  `atencao` quando sobra, `info` enquanto ninguém conferiu ou o cadastro não
  abriu — e o DETALHE do erro fica para a janela, porque na pílula ele viraria
  três linhas, que é a altura que este cartão não tem.
  **O resumo é apurado quando a aba é MOSTRADA, não na construção.** O
  esqueleto (a pílula e o link) nasce no `_build`, porque custa microssegundos;
  quem custa é LER os dois JSON, e isso acontece no `ao_abrir()` — o mesmo
  gancho que o Início usa, chamado por `comprovantes_app.mostrar` a cada troca
  de aba. As doze abas somam ~1,2 s na abertura do app (a Início sozinha
  ~670 ms), e pagar disco adiantado por uma linha que ninguém está olhando é o
  oposto do que se quer. De graça: quem corrigiu o cadastro no painel não
  precisa reabrir a aba de propósito — sair dela e voltar já relê —, e há um
  "Conferir de novo" no rodapé da janela. **Custo real: dois arquivos locais.**
  Sem rede, sem ERP e sem navegador, então roda na thread da interface.
  **A leitura do retorno é de VÁRIOS arquivos, e o `.RET` passou a ser
  guardado.** O retorno nunca foi um arquivo só: são até 18 contas no mesmo
  dia, cada uma lida DUAS vezes (a primeira volta `PD`, pendente de
  assinatura; a segunda, depois de o master liberar), e o SicoobNet
  ("Gerenciamento de Arquivos → Obter Retorno") baixa vários de uma vez,
  soltos ou num `.zip`. Um `askopenfilename` no singular, uma janela modal por
  arquivo e 35 rodadas é o caminho mais curto para alguém deixar de conferir
  uma conta. Hoje o diálogo é `askopenfilenames`, aceita `.zip` junto, e
  `retorno_dia.ler_varios` devolve uma lista de `Resumo` **e `Falha`**: o
  arquivo que não é retorno, o zip corrompido e o membro ilegível viram uma
  linha vermelha na tabela em vez de derrubar a leitura dos outros — a essa
  altura o diálogo de escolha já foi fechado, e parar no primeiro erro custa a
  escolha inteira. **Um arquivo só e sem falha continua abrindo a janela de
  sempre**, que é o caso comum e já estava certo; do segundo em diante abre a
  `_janela_retornos`, uma linha por arquivo (empresa, ag-conta, NSA, os quatro
  contadores, total e situação), com o detalhe de sempre a um duplo clique —
  a mesma `_janela_retorno`, reaproveitada, e não uma segunda tela dizendo a
  mesma coisa de outro jeito. A remessa que o registro central não conhece sai
  em âmbar, porque é ela que decide o que dá para fazer com a linha: sem
  registro não há o que guardar nem como baixar. "Guardar tudo" é um
  `aplicar_retorno` por remessa, e uma que falhe não fala pelas outras; "Dar
  baixa no Mais Controle" junta as linhas `ok` de TODAS as remessas conhecidas
  num saco só, porque a baixa não depende da conta pagadora — ela casa pela
  `referencia` do item, que é o id do lançamento no ERP.
  **O retorno casa por DOIS caminhos, e o segundo é o "seu número"
  (04/09/2026).** O primeiro é o header do arquivo — convênio + NSA —, e ele
  falha em casos reais: retorno de remessa gerada por outra máquina antes do
  registro central, convênio reescrito no painel, NSA ajustado à mão. Até aqui
  isso virava `remessa_desconhecida`: a tela lia o arquivo e não guardava nem
  dava baixa, porque a `referencia` de cada linha — o id do lançamento no ERP —
  só existe com a remessa conhecida. **O "seu número" é a chave melhor para o
  segundo caminho porque ela é NOSSA**: `yymmdd-NNNN[-OC…]`, 20 posições que
  nós definimos e o banco devolve idênticas, únicas no dia entre todas as
  contas e todas as máquinas desde o índice
  `remessa_item_seu_numero_unico_no_dia`, e o `remessa_item` a guarda com a
  `remessa` ligada. Falhando o header, `retorno_dia._itens_da_remessa` pergunta
  `historico.remessa_dos_seus_numeros([seu de cada pagamento do arquivo])`;
  achando, o `Resumo` passa a carregar o convênio e o NSA **DO REGISTRO** (é
  para essa remessa que o `aplicar_retorno` grava e é esse número que nomeia a
  cópia do `.RET`), guarda os do arquivo em `convenio_do_header`/`nsa_do_header`
  e marca `casado_pelo_seu_numero` — que vira a linha de aviso na janela e o
  prefixo "reencontrado ·" na lista consolidada, porque a partir daí os números
  da tela não são os do arquivo que a pessoa tem aberto no SicoobNet.
  **Ele exige que TODOS os "seus números" achados caiam na MESMA remessa.** O
  índice é PARCIAL pela data (`criado_em >= 2026-09-05`), porque o histórico é
  append-only e a repetição de 20/08/2026 continua lá dentro — naquele dia a
  segunda remessa do dia repetiu `260820-0004`…`0010`. Um número daquela época
  aponta para duas remessas, e escolher uma é aplicar o retorno na remessa
  errada: dar por pago o pagamento de outra conta e baixar o lançamento errado
  no ERP. Duas remessas, ou nenhuma, devolve `None`, e o desfecho volta a ser o
  `remessa_desconhecida` de sempre — que é o que já existia e não custa nada.
  A consulta da nuvem **não filtra estado**, ao contrário do `_procurar`: aqui
  não se pergunta onde o pagamento ainda vale, e sim de que remessa o arquivo
  fala, então a descartada que compartilhe o número é a segunda candidata que
  faz recusar. O espelho local (`cnab240.Historico.remessa_dos_seus_numeros`,
  que substituiu o `item_por_seu_numero`) filtra vivos, como o resto dele — e o
  app pergunta sempre à nuvem, pelo `Espelhado`, porque o caso que este caminho
  existe para resolver é o retorno de uma remessa gerada em OUTRA máquina.
  **O `.RET` é COPIADO para a pasta da conta, e nunca sobrescrito.** Até aqui
  ele ficava só onde o navegador o baixou: passada a janela, a única prova do
  que o banco respondeu era o que tinha ido para o banco de dados. Agora, ao
  guardar, `retorno_dia.guardar_copia` grava
  `RET_<EMPRESA>_<AG>-<CONTA>_<NSA>_<AAAAMMDD-HHMM>.RET` na pasta do `.REM`
  que aquela remessa gerou (o caminho vem do próprio registro,
  `remessa.arquivo`) — pergunta e resposta na mesma pasta —, caindo em
  `<destino do dia>/_RETORNOS/` quando a pasta não existe nesta máquina.
  **Copiar e não mover**: o arquivo está na pasta de downloads, é de lá que a
  pessoa o reabre, e movê-lo faria sumir o que ela acabou de baixar. **Nome
  repetido vira `-2`, `-3`…, jamais sobrescrita**: o mesmo NSA é lido duas
  vezes, e o primeiro `.RET` é a prova de que o arquivo foi ACEITO — é o mesmo
  defeito que o `retorno_historico` fechou do lado do banco. A cópia é
  best-effort e vem DEPOIS do `aplicar_retorno`: falhar ali vira uma linha no
  Registro, nunca um retorno que deixou de ser guardado.
  **O zip é lido em memória, sem `tempfile`.** `zipfile.read(nome)` devolve os
  bytes do membro sem tocar o disco, e o `zipfile` já está no exe (o
  `atualizador.py` troca o `codigo.zip` com ele). Extrair para `tempfile`
  traria um módulo da biblioteca padrão que ninguém importa hoje, e módulo que
  ninguém importa não entra no exe — é a v1.0.71 da regra de ouro, medida por
  `tests/test_imports_do_motor.py`. É por causa do zip que a regra da leitura
  mora em `retorno_dia.ler_conteudo(texto, nome, historico)`, sobre TEXTO:
  membro de compactado não tem caminho no disco, e `ler(caminho)` virou a
  casca que abre o arquivo.
  **O cartão "Contas prontas para remessa" é montado quando a aba é MOSTRADA,
  não na construção.** O esqueleto (o `Treeview` e o rodapé) nasce no `_build`,
  porque custa microssegundos; quem custa é LER os dois JSON, e isso acontece
  no `ao_abrir()` — o mesmo gancho que o Início usa, chamado por
  `comprovantes_app.mostrar` a cada troca de aba. As doze abas somam ~1,2 s na
  abertura do app (a Início sozinha ~670 ms), e pagar disco adiantado por uma
  tabela que ninguém está olhando é o oposto do que se quer. De graça: quem
  corrigiu o cadastro no painel não precisa reabrir a aba de propósito — sair
  dela e voltar já relê —, e há um "Conferir de novo" no rodapé. **Custo real:
  dois arquivos locais.** Sem rede, sem ERP e sem navegador, então roda na
  thread da interface.
  Cinco colunas — `CONTA (ERP) · EMPRESA · AG-CONTA · CONVÊNIO · SITUAÇÃO` —,
  e a situação é `✓ pronta`, `⚠ falta: agência, convênio` ou `· aviso: …`: o
  símbolo vem de `widgets.MARCAS_ESTADO` e a cor da tag do `widgets`, nenhuma
  escrita aqui. **Falta é `atencao` e não `erro`** porque nada falhou — o
  cadastro está incompleto e ninguém tentou gerar nada ainda. O rodapé da
  janela diz "corrija no painel do Supabase e reabra o app", e o "reabra" não é
  zelo: o cache só é regravado na abertura (`nuvem.cadastro.sincronizar`).
  A MESMA lista aparece no lugar dos dois recados genéricos do `gerar_remessa`:
  quando os `carregar()` levantam (aí sem tabela, porque não há cadastro para
  conferir — o que o recado ganhou foi o `contas_mc.carregar` dizendo QUAL
  linha está torta) e quando `pagadores` sai vazio, onde "Nenhuma conta marcada
  gera remessa" passa a listar `conta: faltas` — todas as faltas, e não só o
  primeiro motivo, porque quem lê ali vai consertar.
  **Achado K: o dia em que NENHUM arquivo sai também é um dia em que alguém
  rodou.** `_gravar_remessas` só chamava `auditoria.registrar` no caminho em
  que houve arquivo, e o cartão "Contas sem remessa" do Início mostrava "—" —
  exatamente o que ele mostra quando ninguém rodou nada. O pior dia do mês
  ficava indistinguível de um dia comum. Hoje registra nos dois desfechos, com
  `resultado="atencao"` quando nada saiu, e a aritmética é a mesma função pura
  nos dois (`remessa_dia.contas_sem_remessa`): escrita duas vezes, seria o
  mesmo cartão dizendo duas coisas.
  **O "Painel do dia" é JANELA e é um botão da BARRA DE AÇÕES, e as duas
  coisas são a mesma régua** (`_janela_painel_do_dia`, 04/09/2026). Ele entra
  na linha de "Abrir planilha" / "Abrir local da remessa" / "Ler retorno",
  porque tem o papel deles — não é passo do fluxo, é uma janela que se abre
  para olhar o que já aconteceu, e o arquivo chega ao SicoobNet horas depois.
  Uma FAIXA nova ali entraria na doca, presa no pé junto do Registro, e
  sairia da parte da aba que rola em toda rodada (antes de 11/09 saía do
  próprio Registro — foi o que o PR #55 pagou com a tabela de prontidão); um
  botão a mais na mesma linha custa largura, e largura sobra. Dez colunas —
  `EMPRESA · AG-CONTA · ARQUIVO Nº · GERADA ÀS · SITUAÇÃO · PAGOS · AGUARDA ·
  REJEIT. · SEM RESP. · TOTAL` —, com a SITUAÇÃO antes dos contadores porque
  ela é a resposta e os quatro números são a conferência. Um `CampoData` com
  hoje e "Recarregar" no alto; toda ação escreve no Registro da aba e recarrega
  a lista, porque decidir a próxima pelo que já estava na tela é decidir pelo
  que era verdade quando a janela abriu.
  **O rodapé habilita o que a linha aceita, com uma exceção deliberada**:
  "Marcar como enviada" só acende em `gerado` (`painel_dia.pode_marcar_enviada`)
  e "Abrir a pasta" só com `arquivo` gravado, mas **"Descartar…" continua
  clicável mesmo quando a resposta é não** — a recusa de `pode_descartar` diz
  POR QUE (o item que o banco já pagou), e botão apagado não ensina isso a quem
  precisa justamente entender por que aquela remessa não sai da frente. A trava
  de estado é conferida ANTES de pedir o motivo: escrever a justificativa e só
  então ouvir "não dá" é o pior desfecho possível desta tela. E o registro
  central confere as duas regras DE NOVO ao gravar — `marcar_enviada` e
  `descartar` releem a remessa —, o que não é redundância boba: a regra do item
  pago precisa dos ITENS, e outra máquina pode ter guardado um retorno desde
  que a janela abriu.
  **Sem nuvem a janela ABRE**, ao contrário do `gerar_remessa`, que é a única
  operação do app que para: aqui a tela é de acompanhamento, e recusar-se a
  abrir esconderia até o recado que explica por quê. Ela abre com a linha de
  aviso preenchida e sem linhas — a mesma linha que carrega a data inválida, o
  erro da consulta e o "nenhuma remessa neste dia", porque as quatro respondem
  à mesma pergunta (por que a tabela está vazia?) e três labels dariam três
  lugares para procurar a resposta.
  **"Gerar HTML dos pagamentos" é PROVISÓRIO** (11/09/2026, até a remessa
  CNAB virar o caminho do dia). Botão da barra de ações, aceso depois do
  passo 2: grava na pasta da planilha `pagamentos_<período>.html` (todas as
  contas do `self.resultado`, com "Copiar" e a caixa "já paguei", guardada
  pelo id do lançamento) e `pagamentos_pessoa_fisica_lancamento_<período>.html`
  (a conta PESSOA FISICA - APENAS LANÇAMENTO, tirada da lista do passo 1 —
  que traz vencimento, categoria, nº doc e centro de custo —, com o PDF no
  layout do Mais Controle), e abre o geral. Sem ERP e sem rede, na thread da
  interface. Substitui o script que rodava fora do app. Os modelos são
  TEXTO em `pagamentos_dia/modelos_html.py` (o `codigo.zip` não leva
  `.html`), a regra é `pagamentos_dia/html_pagamentos.py` (pura, com
  `tests/test_html_pagamentos.py`), e nada da empresa mora no repositório: o
  logotipo e o rodapé do PDF vêm de `logo_relatorio_pf.png` e
  `rodape_relatorio_pf.txt` ao lado da planilha (ou do app), e faltando saem
  em branco. **A descrição do HTML não é a da planilha** (dono, 14/09/2026):
  `html_pagamentos.descricao_para_colar` monta, das peças soltas que o
  registro leva (`nf`, `nf_anexada`, `oc_da_descricao`,
  `descricao_lancamento`, `utilidade`), o texto de colar no banco:
  centro de custo SEMPRE na frente (é por ele que o Anexar casa o
  comprovante), depois "NF x OC y" / "OC y" / "NF x". O rótulo "NF" só sai
  com nota fiscal ANEXADA (`nf_anexada`, de `relatorio.tem_nf_anexada`;
  registro sem a chave fica sem rótulo; boleto com "NF" no nome só conta se o
  texto confirmar a nota; ficha de arrecadação também fica sem "NF"; dono,
  01/10/2026). Sem NF nem OC, vale a descrição do lançamento, ou a forma curta
  "C x M y" na medição de mão de obra.
  **Documento sem OC leva também a descrição do lançamento** ("CC desc NF x" /
  "CC desc x", dono, 01/10/2026), na planilha (`relatorio.monta_descricao`,
  corte em palavra em 110) e no HTML; com OC nada muda. A descrição cede
  primeiro ao limite do banco, depois o centro de custo, e o documento e a OC
  nunca são cortados. Centro de custo e número do documento já presentes na
  descrição não se repetem (por palavra inteira; o número só sai com 4+
  dígitos, porque o curto pode ser lote), e o rótulo NF/NFE/NF-E/NOTA que vinha
  antes do número repetido sai junto (`relatorio.tira_rotulo_de_nota`), para
  não sobrar "NF" sem nota anexada nem "NF NF 1234". Medição e utilidade
  seguem na forma curta. Sem acento, sem caractere especial e sem menção de
  reembolso, com o hífen ENTRE DÍGITOS preservado ("LT 10-11" virando "LT 10
  11" faria o matcher casar o lote 10); no máximo 140 caracteres em conta do
  Inter e 100 nas outras (o Sicoob "deixou digitar 140, mas vira e mexe
  limita"), cortando em fronteira de palavra. No reembolso, a coluna do
  favorecido mostra quem recebe, "(reembolso de <favorecido>)".
  **A remessa CNAB usa o MESMO texto** (revisão final, 01/10/2026):
  `remessa_dia.etiqueta_do_banco` chama `descricao_para_colar(partes, None,
  limite)` com o limite do campo (38 no Pix, 24.3A; 30 no boleto, 09.3J), e as
  peças vêm em `Candidato.partes`. Antes a descrição da planilha ("CC +
  descrição + doc") ia crua e o `fmt_alfa` cortava à direita: o documento, no
  fim, era o primeiro a sumir. Registro sem as peças (teste antigo) cai na
  descrição da planilha. O "seu número" e os valores não mudam.
  **Rateio entre lotes vizinhos encurta** (`cc_compacto`, dono, 28/10/2026:
  "muito grande a descrição"): "X QD 1 LT 7A | X QD 1 LT 7B | X QD 1 LT 7C"
  sai "X QD 1 LT 7A 7B 7C" — no HTML e na remessa. O primeiro centro de
  custo fica inteiro (é a obra que o `matcher._features` acha na
  descrição); os seguintes perdem só o começo repetido.
  **Ordem das contas** (`ordenar_contas`, dono, 28/10/2026): `gravar(
  primeiras=)` põe na frente as contas que aportam/distribuem no dia (a
  tela as calcula por `decisoes.contas_que_aportam`, a que manda mais
  primeiro) e o resto por quantidade de pagamentos, da maior para a menor.
  Sem `primeiras` (Remessa/Retorno), só a quantidade.
  **Bloqueio do Copiar** (`_motivo_do_bloqueio`): a linha JÁ PAGO também fica
  sem o Copiar do boleto/Pix, com o motivo "já pago — não pagar de novo"
  (copiar o dado de quem já pagou é pagar em dobro); o travessão (U+2014) do
  status "ATENÇÃO — motivo" sai da frase do motivo.
  **Aporte, transferência e distribuição são PAGAMENTO da conta que manda**
  (dono, 03/12/2026, revogando o "só a informação, sem os pix" de 22/10: ele
  deixou de transferir duas vezes porque a transferência só aparecia num
  quadro à parte; só pela tela "Pagamentos do dia"). `gravar(movimentos=)`
  recebe os movimentos do dia (os da aba Regras e os à mão; quem junta e tira
  os repetidos é `tela_do_dia/decisoes.movimentos_do_dia`) e
  `aportes_nas_contas` devolve um `Encaixe` com três destinos. (1) **Linha na
  conta que manda** (`de`): chave, valor, descrição ("APORTE|TRANSF|
  DISTRIBUICAO <de> PARA <para>"), QR, caixa de pago e Excluir. A conta do
  painel que não tem pagamento no dia GANHA um bloco (`gravar(rotulos=)`).
  (2) **"Aportes a pedir"** (`DATA.pedidos`): aporte de quem não é conta do
  painel (diretor, sócio), com a mensagem de WhatsApp pronta e "Copiar
  todas"; fora do total. (3) **Só informado** (`DATA.movimentos`, "sem conta
  certa"), com aviso: origem ambígua ou desconhecida, ou tipo não declarado
  na aba Regras (`TIPO_OUTRO_REGRAS`) — nunca some.
  `de` casa em duas passadas por `util.norm_espaco`: nome exato da conta do
  ERP, depois rótulo do painel (`rotulo_de=`, na tela `_rotulo_que_cobre`). A
  linha soma no total da conta e no geral (`Gerados.aportes_na_conta`), não
  tem nível e mora na chave PRÓPRIA `conta["aportes"]`, nunca em `entries`
  (que o "Conferir agendamentos" e o `pagamento_api.lote` leem); o bloco que
  só tem aporte nem volta em `agendamentos_sicoob.ler_html`. Não é
  `Resultado.contas`: não vai à remessa nem à planilha. O id
  (`aporte|transf|distrib:<de>:<para>:<centavos>:<n>`) é estável, para a marca
  PAGO sobreviver a gerar de novo. O HTML de pessoa física não os recebe.
  **As chaves moram no `pix_contas.json`** ao lado do exe (`pix_contas.py`),
  fora do repositório. Casamento EXATO de nome; nome em dois registros não
  escolhe; chave que não confere (letra O por zero, caractere de outro
  alfabeto, DV) nunca vira Copiar nem QR: sai agência e conta, com aviso. Sem
  arquivo ou sem cadastro a linha sai igual, com o aviso na linha e no
  Registro. Testes: `tests/test_html_aportes_na_conta.py`.
  **Revisão de dinheiro (03/12/2026)**: `dado_para_colar` reconhece a chave
  aleatória ANTES de contar algarismos (1 em 100 tem 10, 11 ou 14 e saía só
  com eles, em toda linha Pix); distribuição à mão de par que a aba Regras já
  define é só informada ("em dobro"); aporte que a Regras diz sair de conta
  nossa (`propria`) e cuja conta não se acha nunca vira pedido; lançamento do
  ERP de mesmo valor para quem recebe avisa na linha (`_ja_no_erp`); valor
  mudado depois de marcado pago avisa (`marcaDeOutroValor`); "Copiar todas" é
  por quem manda; arquivo do dia ilegível pergunta antes de gerar.
  **A seção vem logo DEPOIS do quadro-resumo, antes das contas** (dono,
  23/10/2026: no fim da página ele não a achou e pensou que os aportes não
  tinham vindo), como a dos pedidos, e o resumo ganha as linhas "Aportes a
  pedir" (`pedResumo`) e "Movimentos do dia: N · R$ total ↓" (`movResumo`), com link para ela e "(fora do total geral)" ao lado.
  **Coluna VENC.** (dono, 23/10/2026, "já havia solicitado"): cada linha das
  contas leva o vencimento do lançamento, entre TIPO e DADOS. A data é a de
  `relatorio.data_do_item` (o `plannedDate`, o mesmo campo que filtra o
  período e que o HTML de pessoa física já chama de vencimento), gravada pelo
  `montar_registros` em `registro["vencimento"]` (ISO ou "") — então vale para
  as duas abas, e a linha dividida em N boletos (`boletos_somados`, que copia
  o registro) leva o mesmo vencimento. `contas_do_html_geral(resultado,
  dia=)` a põe em `entries[].vencimento` ("dd/mm/aaaa" ou "") e
  `entries[].vencido` (antes do `dia`; o `gravar` passa o PRIMEIRO dia do
  período). Vencido sai numa etiqueta vermelha com "VENCIDO HÁ N DIAS · já não foi pago?", a linha
  fica rosada, SOBE para o topo da conta (o mais antigo primeiro, ordem
  estável no resto) e o cabeçalho da conta diz "N vencidos no topo" (dono,
  09/11/2026); sem data (linha à
  mão, `tela_do_dia.geracao.registro_a_mao`) mostra "—". A planilha Excel
  NÃO ganhou a coluna: mexer nas colunas do `gerar_excel` desloca o TOTAL e
  as larguras, e isso não é trivial. Testes: `tests/test_html_vencimento.py`.
  **Para remover**: apagar os dois módulos e o teste, o método
  `_gerar_html_pagamentos` e as linhas marcadas "HTML provisório" deste
  arquivo (import, botão `b_html` e as duas que o acendem e apagam), e este
  parágrafo.
- `pagamentos_dia/html_pf.py` — **o HTML das contas PF e Moura Dantas** (aba PF
  da tela do dia, 12/11/2026; ver `arquitetura-tela-do-dia.md`). Puro: separa
  o `Resultado` (saem direto pelo `regras_pf.json`, cartão/link; os reembolsos
  dos sócios vão sempre no HTML, e um botão no topo os põe na lista ou na parte
  recolhida — 24/11/2026), monta os códigos (ITF do boleto, QR que veio
  pronto, ou QR Pix estático pela chave com a descrição no sub-campo 02 do
  campo 26, no máximo 99 no campo — `limite_da_descricao`) e desenha a página.
  `montar_registros(contas_escolhidas=)` / `Entradas.contas_escolhidas` /
  `ler_pagamentos(contas_escolhidas=)`: as contas marcadas entram mesmo sendo
  "APENAS LANÇAMENTO"; None = a régua de sempre. Testes: `tests/test_html_pf.py`.
- `pagamentos_dia/agendamentos_sicoob.py` + `extratos_sicoob/pendencias.py` —
  **"Conferir agendamentos"** (dono, 15/10/2026), botão da barra de ações,
  sempre aceso. **Desde 23/10/2026 o que não é tela mora em
  `pagamentos_dia/conferir_agendamentos.py`** (`separar`, `ler_no_banco`,
  `abrir_janela`, recados), que a aba "Pagamentos do dia" também chama
  (`tela_do_dia/agendamentos_na_tela.py`, ver `arquitetura-tela-do-dia.md`);
  o frame da Remessa ficou só com a escolha do HTML e a thread, e o
  comportamento dele não mudou (sem `perguntar`, a conta de outro acesso do
  Sicoob continua "não conferida"). Guardado por
  `tests/test_conferir_agendamentos.py`. Confronta um HTML dos pagamentos JÁ GRAVADO (escolhido num
  diálogo; sugere o desta sessão ou o `pagamentos_*.html` mais novo da pasta)
  com as **transações pendentes de assinatura** de cada conta Sicoob dele, e
  abre uma tabela por conta. **Só leitura no banco**: nada é assinado,
  cancelado nem alterado. O Chrome é o `SicoobClient` de sempre (perfil do
  exe, extensão, pt-BR), numa thread PRÓPRIA e não na do ERP; o login é da
  pessoa. `sicoob_ocupado` (ligado pelo `comprovantes_app` à aba Extratos)
  recusa começar com o mesmo perfil em uso. A conta do Sicoob sai do MESMO
  caminho da remessa (`remessa_dia._escolher_conta`), sem cobrar convênio.
  A API é a da tela `#/pendencia-assinatura`: `GET …/transacao-pendente/contas`
  diz a conta ABERTA, e só se ela for a pedida vai o `POST …/consultar`
  (`tipo` 0 = Todas), mês a mês, do dia 1 deste mês ao fim do seguinte; 400
  "Não existem resultados" é lista vazia, qualquer outro erro é falha da conta
  (nunca "nada pendente"). **O casamento é pelo valor em centavos e o nome só
  desempata** — o banco escreve o recebedor do jeito dele (MEI com CNPJ na
  frente, razão social inteira), e reembolso vai para quem pagou: valor que
  bate com nome que não divide palavra sai âmbar ("conferir quem recebe"), não
  erro. Sobra dos dois lados com a MESMA descrição vira "valor diferente no
  banco" (o boleto agendado com R$ 0,00 de 15/10/2026); o resto é "não está
  agendado" (vermelho) ou "agendado e não está no HTML" (âmbar).
  **Travas da revisão de dinheiro (15/10/2026)**, cada uma com teste:
  no reembolso só vale o nome da PESSOA (o "(reembolso de <loja>)" fazia o
  Pix para a loja sair verde); o nome prova só de três jeitos
  (`pontos_do_nome`): os dois IGUAIS fora a forma jurídica, duas palavras
  próprias em comum, ou uma quando é a única própria do nome do HTML —
  ramo de negócio, sobrenome e prenome comuns (`GENERICAS`) não contam, e
  nome maior no banco ("NOVA CASA DAS TINTAS") não é o mesmo; os pares
  provados são escolhidos do mais forte ao mais fraco na conta inteira; em
  boleto o banco não devolve o recebedor e a prova é a descrição colada,
  inteira ou cortada PELO BANCO (o texto do banco como começo do HTML, nunca
  o contrário, com 20+ caracteres, 60% do texto e sem cortar número); linha
  JÁ PAGO só disputa agendamento depois das vivas e só com prova — casada é
  vermelha ("pagamento em dobro"), sem par não é falta; linha com
  `bloqueio`, ou pendência fora de PENDENTE_ASSINATURA, nunca sai verde;
  toda conta do Sicoob nasce "não lida", e a que não foi conferida (leitura
  parou ou cadastro não diz a conta) aparece em VERMELHO no topo da janela —
  só a de outro banco fica neutra; duas contas do
  ERP com o mesmo número são conferidas juntas; a consulta começa no dia 1
  do mês PASSADO. Fica em aberto: a API devolver a lista paginada (não foi
  visto com 25 itens numa conta).
  **Toda conta do Sicoob do HTML é conferida (21/10/2026).** As subcontas de
  investidor moram na `entidade`, não no cadastro de contas do Sicoob, e
  saíam "fora da conferência" (cinco da holding naquele dia). Quando o
  cadastro não dá a conta, `conta_sicoob` usa o número escrito na pasta ou
  no nome da conta do ERP (`numero_no_nome`: UM número `NN.NNN-D`, devolvido
  com o ponto, que é como o seletor do Sicoob o escreve); conta fora do
  `contas_mc.json` também, se o nome diz SICOOB. `pendencias` só garante que
  a conta lida é a PEDIDA, não que o número é desta conta: por isso número
  que já é de outra conta do cadastro, ou pasta e nome com números
  diferentes, ficam vermelhos. Conta fora do mapa cujo nome TERMINA em outro
  banco (" - INTER", "BRADESCO 48147") é "outro banco", não "Sicoob não
  conferida"; banco no meio do nome não conta.
  **A janela é o resumão + a marca "Conferido"** (dono, 21/10/2026): no topo
  contas lidas, batem, com diferença, não conferidas, totais HTML × banco e
  contas marcadas; embaixo a tabela, com a coluna ☐/☑ — clique ou Espaço. Na
  linha marca a linha; na conta, a conta inteira (com pergunta se ela tem
  vermelho ou linha sem marca). Linha que bate é ✓ e não se marca. As marcas
  ficam em `<html>.conferido.json`, ao lado do HTML, com quem e quando, e a
  chave leva o que foi VISTO (valores, nomes, situação e o `id` da linha do
  HTML; na conta, as chaves de todas as linhas): uma leitura nova que mude
  qualquer linha a deixa sem marca. Conta NÃO LIDA não se marca. A regra é pura
  (`resumao`, `chave_da_linha`, `chave_da_conta`, `ler_marcas`,
  `gravar_marcas`) e tem teste.

- **Quatro ganchos opcionais para a aba "Pagamentos do dia"** (entrega 2,
  22/10/2026). Cada um tem padrão igual ao comportamento de antes, e a
  Remessa/Retorno e o Saldo de pagamentos não mudam sem eles:
  (1) `relatorio.montar_registros(..., ids_liberados=())` e
  `confirmacao.remontar(entradas, ids_nao_confirmados=(), *, ids_liberados=())`:
  o liberado sai dos omitidos com o bloqueio anotado em `bloqueio_liberado`;
  vazio = `Resultado` idêntico (`tests/test_ganchos_da_tela_do_dia.py::
  test_sem_liberados_o_resultado_e_identico` e `::test_remontar_sem_liberados_e_o_de_sempre`);
  (2) `registro["descricao_editada"]`, que só a tela põe:
  `html_pagamentos.descricao_para_colar` a honra (limpa e cortada no limite);
  sem a chave o texto é o de sempre (`::test_descricao_sem_a_chave_nova_nao_muda`);
  (3) `remessa_dia._CHAVES_DA_DESCRICAO` ganhou `"descricao_editada"`, repassada
  só quando existe (`::test_remessa_so_leva_a_descricao_editada_quando_ela_existe`);
  (4) `PagamentosDiaFrame.receber_apuracao(leitura, desmarcados=(), *, hoje=None,
  resultado=None)`: com `resultado` pronto da tela ele é usado sem remontar,
  sem ele remonta como sempre (os testes antigos de
  `tests/test_remessa_receber_apuracao.py` passam sem mudança, e
  `::test_resultado_pronto_da_tela_e_usado_sem_remontar` cobre o novo caminho).

- **`boletos_somados.py` — lançamento pago com N boletos** (entrega 5,
  22/10/2026). Pós-processamento puro do `relatorio.Resultado`, só quando a
  linha já saiu do `montar_registros` com "ATENÇÃO — vários boletos no título".
  Quem liga é `confirmacao.Entradas.dividir_boletos` (padrão `False`; só a
  `leitura_do_dia` põe `True`): a Remessa/Retorno, lendo sozinha, continua com
  UMA linha. A regra é de falha fechada:
  - **Divide só com soma exata e título de 1 parcela confirmado no ERP.** O
    conjunto inteiro das linhas válidas soma o lançamento AO CENTAVO
    (`Decimal`), o título tem 1 parcela em aberto e nenhum pagamento anterior.
    O título vem de um GET (`leitura_do_dia.titulo_no_erp`, pelo Chrome do
    app, endereço ainda a confirmar ao vivo). Não leu, não sei, soma não bate:
    NÃO divide, só avisa (`boletos_somados.avisos`).
  - **Mesmo id, mesma descrição.** As N linhas guardam o `id` do lançamento
    (retorno e baixa voltam por ele) e a descrição que o Anexar casa. Nascem em
    ATENÇÃO: desmarcadas na remessa, Copiar bloqueado no HTML.
  - **A parte é identificada por `parte_linha`** (dígitos da linha digitável),
    nunca pela posição: `AnaliseRemessa.candidato(conta, ident, parte_linha)`
    acha o `Candidato` pelo código de barras; sem `parte_linha` é o primeiro do
    id, como sempre. O HTML separa as linhas pelo id `"<id>#<linha>"` (cai em
    `"#k/N"` só sem `parte_linha`; não colide com o à mão `"<id>#mao:<n>"`).
  - **Estado do envio por (id, código de barras)**: a parte paga não herda o
    "rejeitado" da outra; partes que não se separam, com estados divergentes,
    nunca viram "rejeitado". Já enviado segura TODAS as partes (é por id).
  - **Um agendado somado por lançamento**, com `foto["partes"]`.
  - **Baixa de dividido nunca é automática.** `baixa_erp.separar(resumo,
    divididos=)` põe o pago de lançamento dividido "de fora"
    (`MOTIVO_DIVIDIDO`); o dono baixa no ERP quando todas as partes saírem. O
    dividido é detectado pela tela nova (`divididos_do_resultado`) E pelo
    próprio retorno (`divididos_do_retorno`: a mesma referência mais de uma vez
    no mesmo retorno), então a Remessa/Retorno que não dividiu também não
    baixa. Nunca uma baixa parcial N vezes na mesma parcela.

- `pagamentos_dia/nivel.py` — **o nível de cada linha dos dois HTML** (spec
  de 19/11/2026, `docs/superpowers/specs/2026-11-19-html-tres-niveis-parcela-e-letra-de-mao-design.md`):
  "Pode pagar", "Olhe" ou "Não li", com os motivos e a lista do que foi
  conferido. Só CLASSIFICA o que `montar_registros` já decidiu (`status`,
  `conferencia`) e o que a leitura acrescentou (`parcela`, `obs_parcela`);
  **não confere nada novo e não mexe no bloqueio do Copiar**
  (`_motivo_do_bloqueio`, `html_pf.bloqueio_duro` continuam mandando).
  Essenciais são dois, valor e quem recebe: medido em 3.946 linhas de
  set–nov/2026, exigir "nenhum ?" deixaria 4 em 5 linhas fora do verde; com
  os essenciais, 50% "Pode pagar", 46% "Não li", 2% "Olhe" (o "Não li" ganha
  quando os dois valem; os motivos de "Olhe" seguem na linha). O valor conta
  como conferido também pelo código: linha digitável com DV fechando e valor
  embutido igual, ou Pix copia-e-cola com o campo 54 igual. Peça de
  conferência desconhecida é ignorada e os essenciais nascem "não
  conferido": o desconhecido nunca vira verde; situação nova que não comece
  por APTO cai em "Olhe". Duas decisões do dono em constantes:
  `REEMBOLSO_DE_SOCIO_PODE_PAGAR` (True) e `OBS_DE_PARCELA_UNICA_LEVA_A_OLHE`
  (False). O HTML das PJ chama `para_o_html` em cada entrada e
  `rebaixar_no_html` quando acusa a mesma linha digitável em dois
  lançamentos; o das PF calcula no `_cartao`. Diagnóstico de 20/11/2026 nas
  conferências salvas (só PF e Moura Dantas): a régua `_valor_nos_textos`
  acha o valor em 120 de 213 Pix com texto; nos 93 restantes o valor não
  está escrito no anexo (recibo à mão, foto, cupom) — consertar a régua não
  muda isso, a leitura por IA (parte 3 da spec) é que muda. Testes:
  `tests/test_nivel_da_linha.py`, `tests/test_html_nivel.py`,
  `tests/test_html_pf_nivel.py`.
  **Revisão de dinheiro (20/11/2026)**, três travas, cada uma com teste: (1)
  "APTO* (reembolso)" só prova quem recebe quando é sócio do cadastro
  (`registro["reembolso_socio"]`); o aviso "PAGAR PARA" vai para "Olhe",
  porque quem o escreve é quem vai receber; (2) "fornecedor ✓" só prova quem
  recebe com `registro["fornecedor_no_anexo"]` (a régua
  `relatorio.fornecedor_nos_textos` rodada só nos ANEXOS: a observação do
  lançamento também gerava a peça), e registro sem a marca não conta; (3) em
  título parcelado (`parcela.total` ou `registro["total_parcelas"]`, da lista
  do ERP) o "valor ✓" do anexo não prova — pode ser o comprovante de outra
  parcela do mesmo valor —, só o código; e parcelado sem número lido é "Não
  li" também na Remessa/Retorno, que não lê o título. Com a trava (2), nos
  HTML antigos (que não guardam de onde veio o nome) "Pode pagar" fica entre
  23% e 50%; o número real sai do primeiro uso. Fica em aberto, fora deste
  módulo: `ocr_boleto.valor_embutido` trata o 3º dígito da ficha de
  arrecadação 8/9 como referência, e a tabela da Febraban diz 6/8 efetivo e
  7/9 referência — conferir contra uma guia real antes de mexer.
- `pagamentos_dia/parcelas.py` — **qual parcela do título a linha paga**. A
  lista de a pagar traz o total (`numberOfFinancingInstallments`) e não o
  número; ele sai do título inteiro (`trade-payables/<id>`), que a
  `leitura_do_dia` lê só para os lançamentos parcelados (cerca de 2%) e
  guarda em `Entradas.parcelas_erp` — None (Remessa/Retorno) não anota nada.
  Medido em 20/11/2026 em respostas guardadas do mesmo endereço: o `id` de
  `installments[k]` é o `id` do lançamento (5 de 5), a ordem vem em `order`
  (começa em 0) e cada parcela traz `comment`. A ordem entre parcelas de um
  título de várias ainda não foi vista ao vivo (o Chrome do app tinha uma aba
  do ERP travada); a data fica de reserva. `confirmacao.remontar` chama
  `anotar` depois da divisão em boletos; linha dividida (`parte`) não vira
  parcela. Título que não leu: `{"numero": None, "total": N}` e a linha vai
  para "Não li". Testes: `tests/test_parcelas.py`.
  **A autorização de pagamento em título parcelado** (dono, 04/12/2026: medição
  em 2x, nada pago, só "PAGAMENTO AUTORIZADO" anexado, saía "Não li"). A
  autorização fica no TÍTULO; `anotar` põe `parcela["autorizacao_vale"]`
  (`autorizacao_vale`) e `nivel.autorizacao_libera` só aceita título parcelado
  com ela `True`. Cobre a PRIMEIRA parcela a vencer enquanto nenhuma foi paga;
  a k-ésima só com pelo menos k arquivos de autorização no título e um deles
  enviado DEPOIS do `dateOfPayment` da anterior — o dia do envio é o
  `Last-Modified` do S3 (`MCApi.data_do_anexo`, lido por
  `leitura_do_dia.datas_das_autorizacoes` só nos títulos com parcela paga).
  Só a data não bastava (revisão de dinheiro, 07/12/2026): a data da baixa é
  digitada e a folha da 1ª anexada depois de paga pareceria nova. Falha
  fechada em tudo: lista incompleta, ordem e vencimento discordando, campo ou
  data faltando, data de pagamento em número (epoch), item em `paids`. Risco
  que fica: a MESMA folha anexada de novo conta como autorização nova. Sem o
  título lido (Remessa/Retorno), continua segurando. Substituiu a ideia de
  27/11 ("só a última em aberto"), que liberaria a 2ª parcela com a mesma
  autorização da 1ª. Testes: `tests/test_autorizacao_primeira_parcela.py`.

- `pagamentos_dia/leitura_ia.py` + `ia_do_dia.py` + `cliente_anthropic.py` +
  `chave_ia.py` — **leitura por IA de anexo escrito à mão** (spec de
  19/11/2026, parte 3, fase 1; liga em 25/11/2026). `leitura_ia` é a regra
  pura (pedido, `conferir`, cache); `ia_do_dia` a liga à leitura do dia:
  `baixar_textos(brutos_ia=)` guarda os bytes do que não tem camada de texto,
  `selecionar` aplica as condições da spec (OCR local sem linha digitável
  válida nem o valor, não é comprovante nem "PAGAR PARA", tipo aceito pela
  API), `ler_candidatos` lê cada anexo UMA vez (`leituras_ia.json` ao lado do
  exe, chave id + tamanho + data/hash, nunca a URL) com teto de 60 pela API por
  geração, e `montar_registros(leituras_ia=)` grava `registro["leitura_ia"]`.
  **Cliente sem o pacote `anthropic`** (exe novo seria preciso): POST por
  `requests` em `cliente_anthropic`, erro/prazo/HTTP ruim = `LeituraFalhou`.
  **A chave** mora cifrada pela DPAPI em `anthropic.dat` (`chave_ia`) ou, na
  máquina de quem gera, em `_chaves/anthropic-api.txt` (só leitura); sem chave
  `ia_do_dia.da_maquina()` devolve None e `ler_pagamentos(ia=None)` é como
  antes. **Regras de nível**: valor cuja prova veio da IA fica no máximo em
  "Olhe", com "lido por IA: R$ x × lançamento R$ y — estado"; "diverge" marca
  o valor como divergente; falha ou ilegível é "Não li"; título parcelado não
  aceita a IA como prova de valor (só como divergência). **Soma do papel que
  não fecha** (itens × total escrito) com total e outra prova concordando é
  `TOTAL_BATE_SOMA_NAO_FECHA` (Olhe), não "diverge". O bloqueio do Copiar não
  muda. A etiqueta "lido por IA" sai nos dois HTML (`nivel.etiqueta_da_ia`).
  Testes: `test_leitura_ia.py`, `test_cliente_anthropic.py`, `test_chave_ia.py`,
  `test_ia_do_dia.py`, `test_nivel_ia.py`, `test_leitura_ia_na_leitura_do_dia.py`.
- **Pedidos do dono de 26/11/2026** (`tests/test_pedidos_2026_11_26.py`).
  (1) **Foto lida por OCR** (`leitura_do_dia.OCR_DAS_FOTOS`, nas duas cópias da
  leitura): foto que não é aviso "PAGAR PARA" tem o texto lido e entra em
  `textos`/`urls_ocr` — o print do pedido no WhatsApp traz centro de custo,
  fornecedor e valor, e a linha saía "anexo sem texto" (o OCR já era feito na
  escolha da IA e jogado fora; `selecionar` agora reaproveita o da leitura).
  Foto sem texto continua fora de `textos`. Texto de OCR só confirma: a linha
  digitável continua só de PDF. (2) **Papel dividido** (`ia_do_dia.anotar_papeis`):
  o mesmo papel (mesma `chave` do anexo) lido para dois ou mais lançamentos a
  pagar — a OC paga em duas partes, cada uma a um favorecido. Total que diverge
  do lançamento mas fecha com a SOMA deles vale a conferência da soma, com
  "papel dividido em N lançamentos: R$ a + R$ b = R$ total" na linha; nunca
  passa de "Olhe". Irmão fora da lista a pagar desfaz o grupo. (3) **Chave
  repetida na observação** (`observacao_redireciona_pagamento(chave_e_a_paga=)`):
  UMA chave na observação, igual (`mesma_chave`) à que a linha Pix vai pagar,
  não é "manda pagar outra pessoa" (comissão de corretor: "PIX CPF … Corretor
  <nome>"); verbo de pagar com valor continua mandando à mão.
  **Revisão de dinheiro do mesmo dia**: (a) a chave só "confere" quando a
  da linha veio do CADASTRO — com o cadastro vazio a linha paga a chave da
  própria observação e continua à mão; (b) foto nunca é "pagamento autorizado"
  pelo texto do OCR (`eh_autorizacao`: só pelo nome), senão o boleto físico
  carimbado pagaria Pix com o boleto em aberto; (c) foto com texto de
  comprovante não entra nos textos que provam, e o que SÓ a foto prova
  (valor ou fornecedor) marca `registro["prova_pela_foto"]` e a linha não passa
  de "Olhe" (`nivel.MOTIVO_SO_PELA_FOTO`); (d) o papel é agrupado pelo
  CONTEÚDO do arquivo (`papel`, sha256), não pelo id do ERP, e a frase manda
  conferir se nenhum outro lançamento usa o papel (um já pago ou uma
  duplicata somariam igual).
- **Segunda leva de 26/11/2026** (`tests/test_nota_a_mao_e_papel_confirmado.py`).
  (1) **Nota à mão lida por OCR não diz "VALOR DIVERGE"**: o `_valor_unico_diferente`
  só olha anexos com camada de texto (`conferir_documento(textos_sem_ocr=)`). O
  OCR de nota escrita à mão pega um pedaço — o 966,00 de uma linha do meio, um
  rabisco virando "4,42" — e o alarme saía falso (dono: "tem que olhar o valor
  total"); a nota segue "valor ?" e vai à IA. (2) **Papel dividido CONFIRMADO
  vira "Pode pagar"** (dono: "tem que fazer o app conferir, e se bater, colocar
  como pode pagar"): a soma dos lançamentos fecha com o total do papel COM
  segunda prova (`li.BATE`), a OC escrita no papel é a do lançamento ("OC x ✓")
  e nenhum lançamento JÁ PAGO do período tem a mesma OC
  (`anotar_papeis(ocs_pagas=)`, das `leitura.lancamentos` pagas) →
  `ia["dividido_confirmado"]` e o `nivel` não põe o motivo da IA; os outros
  motivos da linha continuam valendo. Sem qualquer das três, segue em "Olhe".
  **Revisão de dinheiro do mesmo dia**: (a) o alarme do OCR não some — valor
  único diferente lido SÓ por OCR vira a peça "valor ? (OCR leu só R$ x — confira
  o total no anexo)" e o status `STATUS_OCR_DIFERENTE` (não APTO: desmarcada na
  remessa, "Olhe"/"Não li" no HTML), salvo quando a IA leu o total do mesmo
  papel e deu `li.BATE`; (b) o papel só se confirma quando os lançamentos LIDOS
  com a OC do papel (pagos e a pagar, qualquer conta — `ids_por_oc` em
  `leitura_do_dia`) são EXATAMENTE o grupo (`papel_confirmavel`), e nunca com
  algum lançamento do período sem detalhe lido (`oc_incerta`: na aba PF nada
  se confirma). **Em aberto, decisão do dono**: um lançamento da mesma OC pago
  FORA do período lido não é visto (o `purchaseOrder` do detalhe traz só id e
  número, sem o total da OC); e uma duplicata lançada SEM OC não entra no
  conjunto.
