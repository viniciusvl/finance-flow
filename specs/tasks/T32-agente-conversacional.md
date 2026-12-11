---
id: T32
title: Agente conversacional com memória e ferramentas da planilha
branch: feature/T32-agente-conversacional
depends_on: T26, T31
acceptance: tests/acceptance/test_t32_agente_conversacional.py
allowed_paths:
  - app/chat_agent.py
  - app/prompts.py
  - app/bot.py
  - app/main.py
  - app/messages.py
  - app/config.py
  - evals/conversa.yaml
---
## Contexto

Com a memória (T30) e a compactação (T31), o bot pode **conversar**. Exemplos:
- follow-ups: "e no mês passado?", "e só no cartão?";
- perguntas abertas: "onde estou gastando mais?", "quanto foi o último Uber?";
- buscas: "quais foram os gastos com farmácia?".

O agente responde usando **ferramentas só de leitura** sobre a planilha da pessoa, com o
resumo e os turnos recentes como contexto. **Gravar gasto continua no fluxo atual**
(extração + botão Confirmar), nunca direto pelo agente.

## Requisitos

### 1. `app/chat_agent.py` (novo)
- `ChatError(Exception)`.
- `TOOLS`: definições de function calling (formato OpenAI). Todas são só de leitura e
  calculadas sobre os `Registro` da pessoa, com as funções de `app.queries`:
  - `total_periodo(inicio, fim, categoria?, metodo_pagamento?)`;
  - `total_por_categoria(inicio, fim)`;
  - `total_por_metodo(inicio, fim)`;
  - `ultimos_gastos(n)`, com `n` entre 1 e 50;
  - `parcelas_futuras()`;
  - `buscar_gastos(texto, inicio?, fim?)`: `texto` contido em `descricao` ou `categoria`,
    sem diferenciar maiúsculas nem acentos; no máximo 20 resultados, os mais recentes primeiro.
  - As datas são ISO `AAAA-MM-DD`.
- `ChatAgent(api_key, model="deepseek-flash", base_url="https://api.deepseek.com", timezone="America/Sao_Paulo", client=None, max_steps=4)`.
- `async answer(pergunta, agora, context, registros_loader) -> str`:
  - **Mensagens:** `system` (`CHAT_SYSTEM_PROMPT` com a data de hoje e o dia da semana no fuso),
    depois `context.as_messages()` (T31), depois `{"role": "user", "content": pergunta}`.
  - **Laço:** `client.chat.completions.create(model, temperature=0.3, tools=TOOLS, tool_choice="auto", messages)`,
    até `max_steps` rodadas.
    - Com `tool_calls`: anexe a mensagem do assistente (com as `tool_calls`), execute cada uma e
      anexe `{"role": "tool", "tool_call_id": id, "content": json}`.
    - Sem `tool_calls`: o `content` é a resposta.
  - **Formato das mensagens:** todas as mensagens enviadas ao cliente são `dict` simples. A do
    assistente leva `tool_calls` serializadas como
    `{"id", "type": "function", "function": {"name", "arguments"}}`.
  - **Planilha lida uma vez:** `registros_loader()` (async) é chamado **no máximo uma vez** por
    `answer`, e só se alguma ferramenta for usada. Exceções do loader (`SheetMissing`,
    `SheetNotCreated`, `ReconnectRequired`, `ReadError`...) **propagam sem mudança**.
  - **Resultado das ferramentas:** JSON com valores já formatados (`format_valor`), datas ISO,
    e listas de registros com `data`, `descricao`, `categoria`, `metodo_pagamento`, `valor` e
    `parcelas`.
  - **Argumento inválido:** data malformada, `n` fora da faixa ou ferramenta desconhecida viram
    `{"erro": "<motivo>"}` como resultado da ferramenta, sem exceção, para o modelo corrigir.
  - **Resposta final:** a resposta é texto do modelo e vai para o Telegram em modo HTML, por isso
    sai com `html.escape`. Vazia → `M.MSG_LEITURA_NAO_SUPORTADA`. Estourou `max_steps` →
    `M.MSG_CHAT_FALHOU`.
  - **Falha do LLM:** exceção do cliente ou resposta malformada → `ChatError`.
- `CHAT_SYSTEM_PROMPT` em `app/prompts.py`, em pt-BR:
  - escopo **só finanças pessoais** da pessoa; fora disso, recuse com educação e diga o que o bot faz;
  - nunca invente valores: use ferramentas;
  - respostas curtas;
  - **não** registra gastos (para registrar, a pessoa manda a mensagem do gasto);
  - resolve períodos relativos ("mês passado") com base na data de hoje.

### 2. `app/bot.py`
`BotService` ganha `memory=None` e `chat_agent=None`, só por nome. Sem eles, o comportamento é
**idêntico** ao da T26. Com os dois:

- **Memória:** em `_process_text`, **antes** de rotear:
  1. `ctx = memory.context(chat_id)`;
  2. `await memory.record(chat_id, "user", text)`.

  Toda resposta de texto enviada nesse fluxo também é gravada como `"assistant"`: perguntas do
  extrator, resumo de confirmação, respostas de leitura e conversa, e mensagens de erro. Use um
  helper de envio único. Ao confirmar um gasto com sucesso, grave `format_registrado(...)`
  como `"assistant"`. Os comandos **não** entram na memória.
- **Roteamento:** `Intencao.LEITURA` e `Intencao.OUTRO` vão para
  `chat_agent.answer(text, recebido_em, ctx, loader)`. `Intencao.ESCRITA` segue o fluxo de
  extração atual.
- **`loader`:**
  - modo multiusuário: `lambda: sheets.registros(user_id)`;
  - modo dono: lê do `GastosRepository` do `read_agent` em `asyncio.to_thread`.
- **Erros:** os mesmos tratamentos da T26 para `SheetMissing`, `SheetNotCreated`,
  `ReconnectRequired` e `ReadError`. `ChatError` → `M.MSG_CHAT_FALHOU`.
- **Comando `/novo`:** `memory.reset(chat_id)` → `M.MSG_NOVA_CONVERSA`. O `M.MSG_HELP` cita `/novo`.
- **Limpeza:** `handle_update` chama `memory.store.purge_expired()` no máximo uma vez por hora (pelo `clock`).

### 3. `app/messages.py`
Novas: `MSG_CHAT_FALHOU` e `MSG_NOVA_CONVERSA`. Não altere as existentes.

### 4. `app/config.py` e `app/main.py`
- `Settings`: `memory_ttl_seconds: int = 21600`, `memory_keep_recent: int = 6`,
  `memory_compact_after: int = 12`, `memory_max_context_chars: int = 6000`,
  `chat_enabled: bool = True`.
- `build_service`: com `chat_enabled`, monte:
  - `ConversationStore(db_path, ttl_seconds=memory_ttl_seconds)` com `init()`;
  - `DeepSeekSummarizer` e `ConversationMemory`;
  - `ChatAgent`, com a chave e o modelo do DeepSeek das settings.

  Passe `memory` e `chat_agent` ao `BotService`, nos dois modos.

### 5. `evals/conversa.yaml`
Chave `conversas` com pelo menos 8 conversas multi-turno, para avaliação manual futura. Cada uma tem `turnos` (lista
de mensagens do usuário) e `espera` (o que a última resposta deve conter ou fazer). Cubra:
follow-up de período, follow-up de filtro, busca por texto, fora do escopo e `/novo`
esquecendo o contexto. Não entra no CI.

## Fora do escopo
Gravar gastos pelo agente; editar ou apagar gastos; deploy (T33).

## Subtarefas (uma por sessão)
1. `ChatAgent` com ferramentas, laço e tratamento de erros + prompt.
2. Integração no `BotService` (memória, roteamento, `/novo`, purge).
3. `Settings`/`build_service` + `evals/conversa.yaml`.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T32 python -m pytest tests/acceptance/test_t32_agente_conversacional.py` passa 100%.
- Os testes de aceite da T16, T20 e T26 continuam passando.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
