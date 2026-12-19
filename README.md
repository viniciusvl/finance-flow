# ai-agent-financas

Agente de IA no Telegram que **lê e grava seus gastos numa planilha específica do Google
Sheets**: registre pagamentos por texto ou áudio e consulte totais, categorias e parcelas.
O modelo da planilha é seu — o agente segue o formato descrito em `config/planilha.yaml`.

```
mensagem (texto/áudio) → Telegram → webhook (Nginx + HTTPS) → FastAPI
   → áudio? Whisper (STT)
   → ROTEADOR (Jev; fallback DeepSeek): escrita | leitura | outro
      ├─ escrita → DeepSeek extrai {valor, moeda, método, parcelas, categoria, ...}
      │            → aplicação calcula as parcelas → [✅ Confirmar] [❌ Cancelar]
      │            → linha nova na planilha, no formato de config/planilha.yaml
      └─ leitura/conversa → agente conversacional (DeepSeek, function calling)
                   → memória da conversa (resumo + mensagens recentes, expira por inatividade)
                   → escolhe ferramentas de cálculo → a aplicação calcula e formata
                   → verificação: todo número da resposta tem que vir de uma ferramenta
```

Em produção: **https://agents.viniciusvl.com/finance-flow**.

Exemplos: *"comprei um tênis de 600 reais em 3x no crédito"*, *"paguei 80 reais no mercado com
pix"*, *"quanto gastei esta semana?"*, *"quais parcelas ainda faltam?"*.

## Princípios

- **O LLM não faz contas:** parcelas, totais, comparações, médias, porcentagens e rankings são
  calculados pela aplicação (ferramentas da T34). O modelo só escolhe a ferramenta e copia o
  resultado já formatado; um verificador (`app/number_guard.py`) barra qualquer número da
  resposta que não tenha vindo de uma ferramenta, da pergunta ou do contexto da conversa.
- **Escrita determinística:** a gravação na planilha é código (sem agente/MCP), idempotente e
  com proteção contra fórmulas.
- **Formato da planilha é configuração:** `config/planilha.yaml` alimenta os prompts e o escritor.
- **Confirmação humana** antes de gravar.

## Stack

- Python 3.12, FastAPI, httpx, pydantic-settings, pyyaml
- [Jev](https://docs.typesafe.ai) (TypeSafe) para roteamento; DeepSeek (`deepseek-flash`)
  para extração, consultas e fallback do roteador
- Whisper (API compatível com a OpenAI) para áudio
- Google: login OAuth 2.0 com PKCE e escopo `drive.file`; Sheets API para criar a planilha
  de cada pessoa; gspread para gravar e ler (service account no modo dono)
- SQLite para pendentes, usuários e tokens (cifrados com Fernet)
- Docker Compose + Nginx + Let's Encrypt no servidor pessoal (Lightsail), sob o subcaminho
  `/finance-flow` do domínio `agents.viniciusvl.com`

## Estrutura

| Caminho | Conteúdo |
|---|---|
| `app/` | aplicação (um módulo por responsabilidade — ver `specs/000-produto.md`) |
| `app/chat_agent.py` | agente conversacional e as ferramentas só de leitura (T32, T34) |
| `app/conversation.py`, `app/memory.py` | memória da conversa e compactação de contexto (T30, T31) |
| `app/queries.py` | cálculos determinísticos usados pelas ferramentas |
| `app/number_guard.py` | verificação de que os números da resposta vieram das ferramentas |
| `config/planilha.yaml` | formato da **sua** planilha (ajuste ao seu modelo) |
| `specs/` | especificações (produto + uma spec por task) |
| `tests/acceptance/` | critérios de aceite executáveis das tasks |
| `tests/unit/` | testes unitários |
| `evals/` + `tools/run_evals.py` | avaliação do roteador/extrator com frases reais |
| `tools/agent_loop/` | runner dos agentes executores (opencode + DeepSeek) |
| `tools/agent_dashboard.py` | painel HTML do andamento dos agentes (`--port 8766`) |
| `deploy/`, `docs/` | deploy e documentação |

## Primeiro acesso: conecte sua conta Google

Cada pessoa usa **a própria planilha, no próprio Google Drive**. Ninguém precisa criar a
planilha nem compartilhá-la por e-mail: o bot faz isso no primeiro acesso.

1. No Telegram, envie **`/conectar_google`** para o bot. O link vale por 10 minutos, e só o
   mais recente funciona: pedir outro invalida os anteriores.
2. O bot responde com o botão **Conectar com Google**. Ao tocar, abre o navegador.
3. Entre com a sua conta Google e autorize. O bot pede só a permissão **`drive.file`**: ver e
   editar **apenas os arquivos que ele mesmo criar**. O resto do seu Drive fica invisível
   para ele.
4. De volta ao site do bot, toque em **Criar planilha** (ou, no Telegram, envie
   **`/criar_planilha`**). A planilha *Controle de gastos* é criada no **seu** Drive, já com
   cabeçalho, listas suspensas e formatos.
5. O bot avisa no Telegram que deu certo, com o link da planilha. A partir daí é só mandar os
   gastos por texto ou áudio.

**Já tem uma planilha?** Envie **`/usar_planilha`** e escolha a planilha no Google Drive pelo
Picker. Ela precisa ser o modelo anual (abas `Jan`…`Dez`) ou o modelo antigo (aba `Gastos`).

```
/conectar_google → botão "Conectar com Google" → login e permissão (drive.file)
   → tela "Criar sua planilha agora?" → [Criar planilha] (ou /criar_planilha no Telegram)
   → planilha criada no SEU Drive → mensagem no Telegram com o link
```

Quem ainda não conectou a conta (ou não tem planilha) recebe uma mensagem explicando o que
fazer **antes** de qualquer gasto ser processado. Digite `/` no Telegram para ver os comandos
e o que cada um faz.

**Como fica a segurança:**
- A planilha é **sua** (você é o dono); o dono do bot não tem acesso a ela.
- O bot guarda só o token de acesso do Google, **cifrado** no banco, e o ID da planilha.
- O login é feito **uma vez**. O acesso continua até você removê-lo em
  [myaccount.google.com/permissions](https://myaccount.google.com/permissions) ou enviar
  `/desconectar`. Se o acesso cair, o bot pede `/conectar_google` de novo e reaproveita
  a mesma planilha.

> **Situação:** o modo multiusuário está ligado em produção (T26). Só usuários em
> `ALLOWED_USER_IDS` são atendidos; quem não está na lista recebe o próprio ID do Telegram
> como resposta, para o dono autorizar.

## Conversa

Enquanto você manda o gasto, o bot mostra a confirmação antes de gravar. Se algo estiver
errado, responda por texto ou áudio (ex.: *"o valor era 300"*, *"foram 6x no cartão"*) e o
bot envia a confirmação corrigida; diga *"sim"* ou toque em Confirmar para gravar.

Além de registrar gastos, dá para conversar sobre eles: *"quanto gastei a mais que no mês
passado?"*, *"qual minha média por semana em outubro?"*, *"quanto % foi mercado?"*, *"e só
no cartão?"*. O agente lembra das mensagens recentes (com um resumo do que veio antes) e
esquece depois de um tempo sem conversa; `/novo` começa uma conversa do zero.

| Pergunta | Ferramenta |
|---|---|
| total de um período, com filtros (inclusive várias categorias juntas) | `total_periodo` |
| por categoria / por forma de pagamento | `total_por_categoria`, `total_por_metodo` |
| "a mais / a menos / comparado com" | `comparar_periodos` |
| "média por dia / semana / mês" | `media_por_periodo` |
| "maiores gastos" | `maiores_gastos` |
| "quantos gastos / ticket médio" | `contar_gastos` |
| "quanto % foi …" | `participacao_por_categoria` |
| "mês a mês" | `evolucao_mensal` |
| últimos gastos, busca e parcelas futuras | `ultimos_gastos`, `buscar_gastos`, `parcelas_futuras` |

## Modo dono: uma planilha única

Enquanto o modo multiusuário não está ligado, o bot grava numa planilha só, a do dono. Crie a planilha com o seu modelo e descreva-o em `config/planilha.yaml` (nome da aba,
colunas na ordem, tipo e formato de cada uma). O agente usa esse arquivo para entender a
planilha ao responder perguntas e para gravar novas linhas; ao iniciar, ele confere se o
cabeçalho da aba bate com o arquivo e não grava nada se houver divergência.

## Desenvolvimento

```bash
python -m pip install -r requirements-dev.txt
cp .env.example .env              # preencha as chaves
python -m pytest                  # testes
python -m ruff check . && python -m ruff format --check .
python -m tools.run_evals --check # casos de avaliação (sem rede)
python -m tools.run_evals --live  # avaliação real (usa as chaves do .env)
```

- Deploy: [docs/deploy.md](docs/deploy.md)
- Fluxo de trabalho (spec-driven + agent loops + gitflow): [docs/workflow.md](docs/workflow.md)
