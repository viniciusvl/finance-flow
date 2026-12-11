---
id: T34
title: Ferramentas de cálculo para o agente — o LLM não faz contas
branch: feature/T34-ferramentas-calculo
depends_on: T32
acceptance: tests/acceptance/test_t34_ferramentas_calculo.py
allowed_paths:
  - app/queries.py
  - app/number_guard.py
  - app/chat_agent.py
  - app/prompts.py
  - app/messages.py
  - tests/
  - evals/
  - docs/
---
# T34 — Ferramentas de cálculo (o agente não calcula)

## Objetivo
O agente conversacional (T32) só **escolhe quais funções chamar** e **copia** os valores que elas devolvem. Toda conta (soma, diferença, média, porcentagem, contagem, ranking) é feita em Python, de forma determinística, e chega ao modelo já formatada.

## Motivação
Hoje as ferramentas devolvem totais, mas o modelo escreve a resposta livremente. Em perguntas como "quanto gastei em janeiro e fevereiro juntos?" ou "quanto a mais que no mês passado?", ele chama a ferramenta duas vezes e faz a conta sozinho. É aí que o LLM erra. Pedido explícito do dono: o agente não deve ver números para calcular, só saber qual função chamar.

## Contexto e restrições
- **Funções puras em `app/queries.py`**, usadas pelas ferramentas. Assinaturas (contrato dos testes de aceite):
  - `total_periodo(registros, inicio, fim, categoria=None, metodo_pagamento=None)`: `categoria` passa a aceitar `str` **ou** `list[str]` (soma das categorias listadas).
  - `comparar_periodos(registros, periodo_a: tuple[date, date], periodo_b: tuple[date, date], categoria=None, metodo_pagamento=None) -> dict[str, ComparacaoMoeda]`:
    - `ComparacaoMoeda` é uma dataclass frozen com `total_a`, `total_b`, `diferenca` (`total_b - total_a`) e `variacao_percentual` (`Decimal | None`).
    - `a` é o período de referência (normalmente o anterior) e `b` o comparado.
    - A variação é `diferenca / total_a * 100`, arredondada a 1 casa (ROUND_HALF_UP); é `None` se `total_a == 0`.
    - Moedas presentes em qualquer um dos lados entram, com 0 no lado ausente.
  - `media_por_periodo(registros, inicio, fim, granularidade, categoria=None, metodo_pagamento=None) -> dict[str, Decimal]`:
    - `granularidade` ∈ {`"dia"`, `"semana"`, `"mes"`}.
    - Média = total da moeda ÷ número de baldes do intervalo, **contando baldes vazios**, com 2 casas (ROUND_HALF_UP).
    - Baldes: dias = `(fim - inicio).days + 1`; semanas = `ceil(dias / 7)`; meses = meses de calendário tocados pelo intervalo.
    - Granularidade inválida → `ValueError`.
  - `maiores_gastos(registros, inicio, fim, n, categoria=None, metodo_pagamento=None) -> list[Registro]`: por `valor_compra` decrescente; empate → data mais recente primeiro.
  - `contar_gastos(registros, inicio, fim, categoria=None, metodo_pagamento=None) -> tuple[int, dict[str, Decimal]]`: quantidade de gastos e ticket médio por moeda (total da moeda ÷ gastos daquela moeda, 2 casas).
  - `participacao_por_categoria(registros, inicio, fim) -> dict[str, list[tuple[str, Decimal, Decimal]]]`:
    - Por moeda, uma lista `(categoria, total, percentual)` em ordem decrescente de total, com o percentual em 1 casa.
    - Os percentuais são arredondados individualmente.
  - `evolucao_mensal(registros, inicio, fim, categoria=None, metodo_pagamento=None) -> list[dict]`:
    - Um item por mês de calendário do intervalo, **incluindo meses sem gastos**: `{"mes": "AAAA-MM", "totais": {moeda: Decimal}, "variacao_percentual": {moeda: Decimal | None}}`.
    - A variação é em relação ao mês anterior da lista, com a mesma regra de `comparar_periodos`; no primeiro mês é `None` para todas as moedas.
    - As moedas são as que aparecem em qualquer mês do intervalo, com 0 onde faltam.
  - `format_percentual(valor: Decimal | None) -> str`:
    - `Decimal("12.5")` → `"+12,5%"`, `Decimal("-3")` → `"-3,0%"` e `Decimal("0")` → `"0,0%"`.
    - `None` → `"sem base de comparação"`.
- **Ferramentas novas em `app/chat_agent.py`** (`TOOLS`, function calling), além das da T32: `comparar_periodos`, `media_por_periodo`, `maiores_gastos`, `contar_gastos`, `participacao_por_categoria` e `evolucao_mensal`. `total_periodo` ganha o argumento `categorias` (array de strings).
  - **Saída das ferramentas sem números crus:** todo valor monetário vai formatado com `format_valor` e todo percentual com `format_percentual`. Nenhum `float` ou `Decimal` cru vai no JSON enviado ao modelo.
  - Cada resultado traz o campo `"texto"`: uma frase pronta em pt-BR com o resultado completo (ex.: `"De 2026-09-01 a 2026-09-30 você gastou R$ 1.234,56; de 2026-10-01 a 2026-10-31, R$ 1.500,00 — R$ 265,44 a mais (+21,5%)."`). Isso vale também para as ferramentas antigas da T32.
- **Prompt (`CHAT_SYSTEM_PROMPT`):** regra explícita de que o agente **NUNCA faz contas** (somar, subtrair, multiplicar, dividir, média, porcentagem, conversão de moeda, contagem).
  - Os valores da resposta são **copiados exatamente** das ferramentas.
  - Se nenhuma ferramenta entrega o número pedido, ele diz que ainda não consegue calcular isso. O prompt deve conter a palavra `NUNCA` e a expressão `faz contas`.
  - Descreve quando usar cada ferramenta: "a mais/a menos/comparado" → `comparar_periodos`; "média" → `media_por_periodo`; "maior/mais caro" → `maiores_gastos`; "quantos/ticket médio" → `contar_gastos`; "quanto % / proporção" → `participacao_por_categoria`; "mês a mês / evolução" → `evolucao_mensal`; "X e Y juntos" → `total_periodo` com `categorias`.
- **Verificação de números (`app/number_guard.py`):**
  - `extrair_numeros(texto: str) -> list[Decimal]` extrai os números de um texto em pt-BR:
    - aceita `1.234,56`, `1234,56`, `35`, `12,5%` e `R$ 35`;
    - ignora datas (`AAAA-MM-DD`, `DD/MM`, `DD/MM/AAAA`) e anos isolados de 1900 a 2100;
    - o sinal `+`/`-` não entra no valor.
  - `numeros_nao_fundamentados(resposta: str, fontes: Iterable[str]) -> list[str]` devolve os trechos numéricos da resposta cujo valor não aparece em nenhuma das fontes. A comparação é por valor (`Decimal`), então `"R$ 1.234,56"` na resposta casa com `"R$ 1.234,56"` ou `1234.56` na fonte.
  - No `ChatAgent.answer`, as fontes são as saídas JSON das ferramentas do turno, a pergunta e o conteúdo das mensagens de contexto (resumo e cauda).
  - Se a resposta final tiver números não fundamentados, o agente faz **uma** nova chamada ao LLM com uma mensagem de sistema de correção, que lista os números e reforça que deve copiar das ferramentas ou chamar a ferramenta certa. Para isso há um passo extra além de `max_steps`.
  - Se ainda falhar, a resposta é a junção dos campos `"texto"` das ferramentas chamadas no turno, ou `M.MSG_CHAT_SEM_CALCULO` se nenhuma ferramenta foi chamada.
  - Loga o evento com o nome `chat.numero_nao_fundamentado` e a quantidade, **sem** os números nem o texto.
- O `ReadAgent` (modo dono) já não deixa o LLM calcular: fica fora do escopo.

## Escopo
- Funções puras, ferramentas, prompt, guard, `MSG_CHAT_SEM_CALCULO` em `app/messages.py` e testes unitários.
- `evals/conversa.yaml`: casos de comparação, média, "X e Y juntos", percentual e evolução.

## Não-escopo
- Conversão de moeda (continua separada por moeda).
- Gráficos.

## Subtarefas
1. Funções puras + `format_percentual` em `queries.py` com testes
2. Saídas das ferramentas formatadas + campo `texto` (antigas e novas)
3. Ferramentas novas e `categorias` no `total_periodo`
4. `number_guard.py` + integração no `ChatAgent` (correção uma vez e fallback)
5. Prompt e evals

## Critérios de aceite
1. [ ] Testes de aceite `tests/acceptance/test_t34_ferramentas_calculo.py` passam.
2. [ ] Nenhuma saída de ferramenta contém `float`/`Decimal` cru: todos os valores monetários são strings formatadas (teste unitário percorrendo o JSON de cada ferramenta).
3. [ ] Com o LLM falso respondendo um número inventado duas vezes, o bot devolve os textos das ferramentas, e o log tem `chat.numero_nao_fundamentado` sem o número.
4. [ ] `python -m pytest -q` e `ruff check . && ruff format --check .` verdes.
