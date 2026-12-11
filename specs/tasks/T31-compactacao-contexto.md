---
id: T31
title: Compactação do contexto — resumo estruturado + cauda recente com orçamento
branch: feature/T31-compactacao-contexto
depends_on: T30
acceptance: tests/acceptance/test_t31_compactacao_contexto.py
allowed_paths:
  - app/memory.py
  - app/prompts.py
---
## Contexto

A T30 guarda os turnos e um `Summary` por chat. Esta task decide **quando** compactar e
**o que** vai para o modelo a cada mensagem:
- **Compactação incremental:** quando a conversa passa de `compact_after` turnos, os mais antigos
  são resumidos junto com o resumo anterior (resumo rolante) e apagados. Ficam os
  `keep_recent` últimos, literalmente.
- **Resumo estruturado:** os campos fixos do `Summary` preservam período, filtros, pagamento
  em edição, preferências e fatos (atômicos, curtos), em vez de um parágrafo livre que perde
  detalhes.
- **Orçamento:** o contexto montado para o modelo não passa de `max_context_chars`. O resumo
  sempre entra; da cauda, saem primeiro os turnos mais antigos.
- **Falha do LLM no resumo não perde nada:** a compactação é adiada. Acima de um teto rígido
  (`hard_limit` turnos), os mais antigos são descartados sem resumo.

## Requisitos

### `app/prompts.py`
- `SUMMARY_SYSTEM_PROMPT`: instrui o modelo a **atualizar** o resumo anterior com os turnos
  novos e devolver **só JSON** com as chaves do `Summary`. Regras do prompt:
  - mantenha os fatos ainda válidos e remova os contraditos;
  - nada de valores inventados;
  - frases curtas em pt-BR;
  - no máximo 10 fatos.

### `app/memory.py` (novo)
- `SummarizerError(Exception)`.
- `DeepSeekSummarizer(api_key, model="deepseek-flash", base_url="https://api.deepseek.com", client=None)`:
  - `async summarize(previous: Summary | None, turns: list[Turn]) -> Summary`.
  - Chama `client.chat.completions.create(model=..., temperature=0, response_format={"type": "json_object"}, messages=[system, user])`.
    - A mensagem `user` contém `previous.to_text()` (ou "(sem resumo anterior)") e os turnos no
      formato `Usuário: ...` / `Assistente: ...`.
  - Resposta inválida (não-JSON, sem `choices`, tipos errados) ou exceção do cliente →
    `SummarizerError`. Corta `fatos` em 10.
- `Context` (dataclass, frozen): `summary: Summary | None`, `recent: tuple[Turn, ...]`.
  - `as_messages() -> list[dict]`: se houver resumo não vazio, primeiro um
    `{"role": "system", "content": "Resumo da conversa até aqui:\n" + summary.to_text()}`;
    depois os turnos recentes como `{"role": "user"|"assistant", "content": text}`, em ordem.
  - `is_empty()` → sem resumo (ou vazio) e sem turnos.
- `ConversationMemory(store, summarizer, keep_recent=6, compact_after=12, hard_limit=40, max_context_chars=6000)`:
  - `async record(chat_id, role, text) -> None`: `store.add(...)`. Se o chat ficou com mais de
    `compact_after` turnos:
    - **compactação:** pega os turnos menos os `keep_recent` últimos e chama
      `summarizer.summarize(store.summary(chat_id), antigos)`. Em sucesso, chama
      `store.compact(chat_id, novo, upto_id=antigos[-1].id)`.
    - **`SummarizerError`:** não compacta e registra um aviso no log, sem o texto da conversa.
      Se mesmo assim houver mais de `hard_limit` turnos, apaga os mais antigos até sobrarem
      `hard_limit`, mantendo o resumo anterior. Use `store.compact(chat_id, resumo_atual_ou_vazio, upto_id=...)`.
  - `context(chat_id) -> Context`: resumo atual e os turnos recentes, cortados pelo orçamento.
    - O orçamento é a soma de `len(text)` dos turnos + `len(summary.to_text())`, e deve ficar
      `<= max_context_chars`.
    - Saem primeiro os turnos mais antigos. O resumo nunca sai.
    - O último turno sempre fica, mesmo sozinho acima do orçamento.
  - `reset(chat_id) -> bool`: delega ao store.

## Fora do escopo
Ligar ao bot e o agente com ferramentas (T32).

## Subtarefas (uma por sessão)
1. `Context`, `ConversationMemory.context` (orçamento) e `reset`.
2. `record` com compactação, fallback e teto rígido.
3. `DeepSeekSummarizer` + `SUMMARY_SYSTEM_PROMPT`.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T31 python -m pytest tests/acceptance/test_t31_compactacao_contexto.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
