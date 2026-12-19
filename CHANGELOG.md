# Changelog

## Não lançado (develop)

- **Dois sistemas no mesmo bot**: `/calendario` (ou `/agendamentos`, `/bot_calendario`) troca
  para o Calendário (projeto calendar-flow) e `/financas` volta para as finanças. O modo de cada
  pessoa fica salvo; no Calendário as mensagens são repassadas ao calendar-flow. Toda mensagem
  das finanças agora começa com "💰 Finanças".
- **Entradas e investimentos**: além dos gastos, o bot registra o dinheiro que entrou ("recebi
  5.000 de salário", na área "Fontes de renda" do mês) e o que foi guardado ou investido
  ("investi 500 no Tesouro", na área "Quanto vou guardar/investir?"). Se o local já existe no
  mês, o valor é somado a ele; senão, entra numa linha nova. Os dois pedem confirmação com os
  botões, como o gasto, e exigem a planilha do modelo (abas Jan…Dez).
- **Saldo depois de cada registro**: ao confirmar um gasto, uma entrada ou um investimento na
  planilha do modelo, o bot mostra o resumo do mês (entradas, saídas, investido e saldo atual)
  e o total investido no ano.
- **Lembrete do dia 1**: todo dia 1, às 9h (Brasília), o bot pergunta se você tem alguma
  entrada para registrar no mês. Uma vez por mês, mesmo se o servidor reiniciar.
- **Correção**: o aviso de valor fora do padrão brasileiro aparece com a formatação certa, e a
  tabela de gastos do mês não é mais dada como cheia quando as últimas linhas estão vazias.

## 0.5.0 — 2026-12-19

- **Planilha apagada ou na lixeira**: o bot confere no Google Drive se a planilha ainda existe
  e não está na lixeira. Se sumiu, explica que dá para restaurá-la pela lixeira do Drive ou
  oferece criar uma nova, inclusive em `/planilha` e `/criar_planilha` (sem link morto).
- **Planilha criada uma vez só**: toques repetidos em "Criar nova planilha" ou "Criar planilha
  de {ano}", dois cliques em "Criar planilha" na web e o `/criar_planilha` repetido não criam
  planilhas duplicadas; quem chega depois ouve "Já estou criando a sua planilha". Recriar a
  planilha apagada só troca o vínculo depois que a nova existe.
- **Virada de ano**: quando o ano já virou, a planilha do ano novo passa a ser a principal. A
  cópia do ano seguinte não fica mais órfã se a limpeza falhar no meio.
- **Gasto de ano anterior**: uma data de um ano anterior ao da planilha agora tem resposta
  (corrigir a data ou `/trocar_planilha`), em vez de silêncio.
- **Gastos iguais não somem**: dois gastos idênticos são gravados os dois no modelo anual, e
  uma compra parcelada que falhou no meio é completada sem duplicar parcelas.
- **Correção do gasto pendente só por 10 minutos**: depois disso, uma mensagem nova (ex.:
  "gastei 30 no uber") vira um gasto novo, e perguntas são respondidas sem mexer no pendente.
- **Outras correções**: textos da IA e da planilha escapados nas mensagens; escolher planilha
  sem erro 500 quando o acesso ao Google falha; aviso de erro chega mesmo com o botão já
  respondido; limpeza de links de login e sessões vencidos; deploy volta à versão anterior
  se o build falhar.
- **Valores só no padrão brasileiro**: a IA escreve os valores como "1.500,00", e uma
  validação sem IA (biblioteca Babel, `pt_BR` estrito) recusa qualquer outro formato. "1.500"
  agora é sempre mil e quinhentos, e nunca R$ 1,50.
- **Segunda chance para a IA**: se o valor vier fora do padrão brasileiro, o bot devolve à IA o
  erro e pede de novo. Se errar outra vez, avisa que não foi possível inserir o gasto na planilha.
- **Botões nos links**: as mensagens com link vêm com um botão para abrir, e o link de
  `/usar_planilha` e `/trocar_planilha` agora tem o domínio completo.

## 0.4.0 — 2026-12-19

- **Planilha criada a partir do modelo** (T41): "criar planilha" gera uma cópia fiel da
  planilha modelo (`SHEET_TEMPLATE_ID`), com as áreas de preenchimento limpas. O nome segue o
  padrão "ANO - Controle de gastos".
- **Feedback sempre** (T41): aviso de "criando…", sucesso ou erro. Qualquer falha inesperada
  responde a pessoa em vez de ficar em silêncio.
- **Correção do deploy**: a extração não mexe mais em `data/` (o banco tinha ficado somente
  leitura no servidor).

## 0.3.1 — 2026-12-19

- **`.env` de produção nos GitHub Secrets**: o deploy gera o `.env` do servidor a partir dos
  secrets do ambiente `producao`; variável nova é só `gh secret set NOME --env producao`.

## 0.3.0 — 2026-12-19

- **Deploy automático**: todo merge na `main` sobe para o servidor (GitHub Actions + SSH, com
  backup, health check e rollback). Ver `docs/deploy.md`.
- **`/conectar_google` e link de login único** (T40, #119): o comando de login com o Google
  agora é `/conectar_google` (`/conectar-google`, `/google` e `/conectar` continuam como
  apelidos). Cada link novo invalida os anteriores da mesma pessoa; a mensagem avisa que o link
  vale 10 minutos e a página "Link expirado" explica que ele pode ter sido substituído.
- **Virada de ano** (T39): compra com parcelas em outro ano pede aprovação e o bot cria a
  planilha do ano seguinte (cópia do modelo, tabelas limpas) e grava as parcelas em cada
  arquivo. `/criar_planilha` também cria a cópia do ano seguinte no modelo anual.
- **Correção do gasto pendente** (T38): antes de gravar, responda por texto ou áudio o que
  está errado ("o valor era 300", "foram 6x no cartão"); o bot reenvia a confirmação até
  você aprovar. "sim"/"pode salvar" grava; "cancela" descarta.
- **Conectar planilha existente** (T37): `/usar_planilha` envia o Google Picker; escolha a
  planilha no Drive e o bot valida/usa. Requer `GOOGLE_API_KEY` no servidor.
- **Modelo anual de planilha** (T36): abas `Jan`…`Dez`, gastos fixos e variáveis; compras
  parceladas viram uma linha por mês (a conta é feita pela aplicação).
- **Onboarding e menu de comandos** (T35): quem ainda não conectou o Google ou não tem
  planilha recebe uma mensagem padrão (com `/google` e `/criar_planilha`) **antes** de o gasto
  ser processado — nada de confirmação de um registro que não teria onde ser gravado.
  Digitar `/` no Telegram agora mostra os comandos com a descrição de cada um
  (`setMyCommands` no startup). `/google` é o comando principal (`/conectar` continua como
  apelido) e `/criar_planilha` cria a planilha pelo próprio chat.
- **O agente não faz contas** (T34, #105): seis ferramentas novas de cálculo
  (`comparar_periodos`, `media_por_periodo`, `maiores_gastos`, `contar_gastos`,
  `participacao_por_categoria`, `evolucao_mensal`) e `total_periodo` com várias categorias.
  Toda saída vai formatada ("R$ 1.234,56", "+12,5%") com uma frase pronta, e
  `app/number_guard.py` barra números da resposta que não vieram de uma ferramenta (uma
  tentativa de correção, depois a resposta usa o texto das próprias ferramentas).
- Valores exibidos arredondam meio para cima (`ROUND_HALF_UP`); a gravação na planilha não muda.
- `buscar_gastos`: o termo buscado volta no campo `busca` (o campo `texto` agora é a frase pronta).

## v0.3.0 — 2026-12-11

- **Multiusuário no bot** (T26, #89): `/conectar`, `/desconectar` e `/planilha`; cada pessoa
  usa a própria planilha no próprio Drive.
- **Conversa com memória** (T30–T32, #91–#93): memória curta com expiração por inatividade,
  resumo estruturado do contexto e agente conversacional com ferramentas só de leitura; `/novo`
  reinicia a conversa.
- **Deploy em https://agents.viniciusvl.com/finance-flow** (T33, #94): Compose próprio
  (`127.0.0.1:3030`), confs de Nginx incluídas no servidor do domínio, sem tocar no my-life-hub.
- Correção: o app não subia em modo multiusuário (`NameError: LoginDeps`, #103).

## v0.2.2 — 2026-10-21

- Consultas com filtro de categoria e forma de pagamento ("quanto gastei com alimentação
  no pix?") (T19, #42).
- Toque duplo em Confirmar responde "Registrado!" sem mostrar "expirou" (T20, #44).

## v0.2.1 — 2026-10-21

- Formato padrão da planilha simplificado para 9 colunas: Data, Descrição, Categoria,
  Forma de pagamento, Parcelas, Valor, Valor da parcela, Moeda e ID.

## v0.2.0 — 2026-10-10

O projeto passa a se chamar **ai-agent-financas**: um agente de finanças pessoais **geral**,
que lê e grava gastos numa planilha específica do Google Sheets (T18, #56).

### Mudanças
- **Planilha do dono:** `config/planilha.yaml` é o exemplo a ajustar ao seu modelo; o agente
  segue esse formato para ler e gravar.
- **Padrões:** fuso `America/Sao_Paulo` e moeda `BRL`.
- **Moedas:** BRL, USD e EUR (`€`).
- **Formas de pagamento:** dinheiro, débito, crédito à vista, crédito parcelado, Pix,
  **boleto**, **transferência** (TED/DOC) e outro.
- Prompts, mensagens, documentação, deploy (`deploy/nginx/ai-agent-financas*.conf`) e casos de
  avaliação genéricos (gastos pessoais).
- **Evals** (78 casos gerais, DeepSeek real): rota **100%**, campos **98,6%**.

## v0.1.0 — 2026-10-09

Primeira versão do agente de gastos (arquitetura v2, issue #23).

### Funcionalidades
- **Registro de pagamentos por texto ou áudio** (Telegram → Whisper → DeepSeek), com
  confirmação antes de gravar e parcelas **calculadas pela aplicação** (T10, T13, T16).
- **Roteador de intenção** escrita/leitura/outro com **Jev** (versão fixada) e fallback no
  DeepSeek (T12).
- **Escrita determinística** no Google Sheets, no formato de `config/planilha.yaml`,
  idempotente e com escape de fórmulas (T06, T11, T14).
- **Consultas**: total por período, por categoria, por forma de pagamento, últimos gastos e
  parcelas futuras — números calculados pela aplicação (T15).
- **Webhook** FastAPI com segredo, deduplicação e processamento em background (T08).
- **Deploy** na EC2: Docker Compose, Nginx/HTTPS (bootstrap em duas fases), `set_webhook` e
  guia completo (T09).
- **Evals**: 62 casos reais; primeira execução: rota 100%, campos 99,2% (T17).

### Base
- Telegram (T02), Whisper (T03), extrator v1 (T04), pendentes em SQLite (T05), domínio (T01).

### Processo / infraestrutura
- Spec-driven com testes de aceite escritos antes da implementação; agentes executores
  (opencode + DeepSeek) em loops com revisão do orquestrador (issue #1).
- Runner: escopo por task, pre-push hook, guard de branches, trava de revisão, watchdog de
  inatividade, `stdin` fechado nas sessões.

### Pendências conhecidas
- Decisões provisórias do orquestrador a confirmar (#23): formato da planilha (D2), métodos
  (D4), moeda (D5), consultas (D6).
- `TYPESAFE_API_KEY` (Jev) ainda não configurada — o roteador usa o fallback DeepSeek.
- Credenciais do Google, domínio e EC2 ainda não provisionados.
- Melhorias: #42 (filtros na leitura), #44 (duplo clique em Confirmar).
