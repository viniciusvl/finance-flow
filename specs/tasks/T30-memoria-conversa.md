---
id: T30
title: Memória curta de conversa por chat (SQLite, com expiração)
branch: feature/T30-memoria-conversa
depends_on: T26
acceptance: tests/acceptance/test_t30_memoria_conversa.py
allowed_paths:
  - app/conversation.py
---
## Contexto

Hoje o bot é **sem estado**: cada mensagem é tratada sozinha. Isso impede follow-ups como
"e no mês passado?" ou "e só no cartão?". Queremos uma memória **curta**: guarda as últimas
trocas e um resumo estruturado do que veio antes, e **some sozinha** depois de um tempo sem
conversa.

Desenho (pesquisa no PR das specs): **cabeça fixa + resumo estruturado + cauda recente**.
- **Resumo estruturado:** os campos fixos reduzem a perda de fatos em comparação com um resumo livre.
- **Cauda recente:** mantém as últimas trocas literalmente.
- **Expiração por inatividade:** limita o contexto a uma conversa.

Esta task entrega **só o armazenamento**. A compactação é da T31 e o uso no bot é da T32.

## Requisitos — `app/conversation.py` (novo)

### Tipos
- `Turn` (dataclass, frozen): `id: int`, `chat_id: int`, `role: str` (`"user"` ou
  `"assistant"`), `text: str`, `created_at: float` (epoch).
- `Summary` (dataclass, frozen), todos com padrão vazio:
  `topico: str = ""`, `periodo_em_foco: str = ""`, `filtros: str = ""`,
  `pagamento_em_edicao: str = ""`, `preferencias: str = ""`, `fatos: tuple[str, ...] = ()`.
  - `Summary.is_empty()` → `True` se todos os campos estiverem vazios.
  - `Summary.to_text()` → texto em pt-BR, uma linha por campo **não vazio**, com rótulos
    fixos (`Tópico:`, `Período em foco:`, `Filtros:`, `Pagamento em edição:`,
    `Preferências:`). Os `fatos` vão como linhas `- <fato>` depois de `Fatos:`. Vazio → `""`.
  - `Summary.to_dict()` e `Summary.from_dict(d)`: ida e volta exata, ignorando chaves
    desconhecidas.

### `ConversationStore(db_path, clock=time.time, ttl_seconds=6*3600, max_chars=2000)`
- `init()`: cria as tabelas `conversation_turns` (id autoincremento, chat_id, role, text,
  created_at) e `conversation_summaries` (chat_id PK, data JSON, updated_at), com índice por
  `chat_id`. Pode ser chamado mais de uma vez.
- `add(chat_id, role, text) -> Turn`:
  - `role` fora de `{"user", "assistant"}` → `ValueError`;
  - texto vazio ou só espaços → `ValueError`;
  - texto maior que `max_chars` → corta e termina com `"…"`, com tamanho final igual a `max_chars`.
  - Antes de gravar, **expira** a conversa se estiver inativa (ver abaixo).
- `turns(chat_id) -> list[Turn]`: em ordem crescente de `id`, depois de aplicar a expiração.
- `summary(chat_id) -> Summary | None`: depois de aplicar a expiração.
- `compact(chat_id, summary, upto_id)`: grava o `summary` (substitui o anterior) e apaga os
  turnos desse chat com `id <= upto_id`, numa **única transação**.
- `reset(chat_id) -> bool`: apaga turnos e resumo do chat; `True` se havia algo.
- `last_activity(chat_id) -> float | None`: maior `created_at` entre turnos e `updated_at` do
  resumo.
- **Expiração:** se `clock() - last_activity(chat_id) > ttl_seconds`, a conversa inteira
  (turnos + resumo) é apagada antes de qualquer leitura ou escrita desse chat.
- `purge_expired() -> int`: apaga todas as conversas inativas; devolve quantos chats foram
  apagados.
- Chats são isolados: nada de um `chat_id` aparece em outro.
- Nunca logue o texto das mensagens.

## Fora do escopo
Resumir/compactar com LLM (T31) e ligar ao bot (T32).

## Subtarefas (uma por sessão)
1. Tipos `Turn`/`Summary` e `ConversationStore` com add/turns/reset.
2. Resumo, `compact`, expiração e `purge_expired`.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T30 python -m pytest tests/acceptance/test_t30_memoria_conversa.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
