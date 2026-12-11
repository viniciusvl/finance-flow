---
id: T26
title: Ligar o modo multiusuário ao bot — /conectar, /desconectar, /planilha e recuperação
branch: feature/T26-multiusuario-bot
depends_on: T21, T22, T23, T24, T25, T29
acceptance: tests/acceptance/test_t26_multiusuario_bot.py
allowed_paths:
  - app/bot.py
  - app/main.py
  - app/messages.py
  - app/read_agent.py
  - app/connect.py
---
## Contexto

As peças do modo multiusuário já existem e estão testadas isoladamente:
- `UserRepository` (T21), `GoogleOAuthClient`/`OAuthStateStore` (T22);
- rotas `/conectar`, `/oauth/callback`, `/planilha/*` (T23);
- `SheetCreator` (T24), `UserSheets` (T25) e `SheetRecovery` (T29).

Só que **nada disso está ligado ao bot**: o `BotService` grava e lê numa planilha única de
service account (modo dono), e o `create_app` não monta as rotas de login. Esta task faz a
ligação, sem quebrar o modo dono.

Regra de modo: se `Settings.multiusuario_ativo` for `True` (as 4 variáveis do OAuth
preenchidas), o app sobe em **modo multiusuário**; senão, sobe em **modo dono**, exatamente
como hoje. A allowlist `ALLOWED_USER_IDS` continua valendo nos dois modos.

## Requisitos

### 1. `app/connect.py` (novo)
- `ConnectService(states, users, user_sheets, public_base_url)`:
  - `async link(t_id) -> str`: gera o PKCE com `gerar_pkce()` (de `app.google_oauth`), cria o state
    com `states.create(t_id, code_verifier)` e devolve
    `f"{public_base_url}/conectar?t={state}"`. `public_base_url` já vem sem barra final.
  - `disconnect(t_id) -> bool`: apaga tokens (`users.delete_tokens`) e o vínculo da planilha
    (`users.delete_sheet`), e chama `user_sheets.forget(t_id)`. Devolve `True` se havia
    tokens ou planilha. **A planilha no Drive da pessoa não é apagada.**
  - `sheet_link(t_id) -> str | None`: `sheet_url(sheet_id)` (de `app.sheet_creator`) se
    houver planilha; senão `None`.

### 2. `app/read_agent.py`
- `ReadAgent.answer(pergunta, agora, registros=None)`: com `registros` (lista de `Registro`)
  usa essa lista; sem ela, carrega do `repo` como hoje. Nenhuma outra mudança de
  comportamento.

### 3. `app/bot.py`
`BotService.__init__` ganha três parâmetros **só por nome**, todos opcionais (padrão `None`):
`sheets`, `recovery` e `connect`. Com `sheets is None`, o comportamento é **idêntico** ao
atual (os testes da T16/T20 continuam passando sem mudança). Com `sheets` presente (modo
multiusuário):

- **Comandos:** comparação sem diferenciar maiúsculas; ignore `@nome_do_bot` e argumentos.
  - `/conectar` → `send_message(chat_id, M.MSG_CONECTAR.format(url=await connect.link(user_id)))`.
  - `/desconectar` → `connect.disconnect(user_id)`: `True` → `M.MSG_DESCONECTADO`; `False` →
    `M.MSG_NAO_CONECTADO`.
  - `/planilha` → `connect.sheet_link(user_id)`: com link →
    `M.MSG_SUA_PLANILHA.format(url=link)`; sem → `M.MSG_PRECISA_CONECTAR`.
  - Qualquer outro comando → `M.MSG_HELP`, como hoje.
- **Confirmar um gasto:** em vez do `writer`, chama
  `await sheets.append_pagamento(user_id, pagamento, nome, self.clock(), pending_id)`.
  - Sucesso: igual a hoje.
  - `SheetMissing` → `await recovery.avisar(chat_id)` e
    `answer_callback_query(callback_id, M.MSG_SAVE_FAILED)`. O pendente **fica** no store.
  - `SheetNotCreated` ou `ReconnectRequired` → `send_message(chat_id, M.MSG_PRECISA_CONECTAR)`
    e `answer_callback_query(callback_id, M.MSG_SAVE_FAILED)`. O pendente fica.
  - `SheetsError` → como hoje (`MSG_SAVE_FAILED`).
- **Consulta (LEITURA):** `registros = await sheets.registros(user_id)` e
  `read_agent.answer(text, recebido_em, registros=registros)`.
  - `SheetMissing` → `recovery.avisar(chat_id)`.
  - `SheetNotCreated`/`ReconnectRequired` → `M.MSG_PRECISA_CONECTAR`.
  - `ReadError` → como hoje.
- **Callbacks `planilha:*`** (`sheet_recovery.handles(data)`): depois da allowlist, chame
  `recovery.handle_callback(callback_id, user_id, chat_id, message_id, data)`.
- `M.MSG_HELP` passa a citar `/conectar`, `/planilha` e `/desconectar`.

### 4. `app/messages.py`
Novas constantes (texto livre, em pt-BR, com HTML do Telegram onde fizer sentido):
- `MSG_CONECTAR` (com `{url}`);
- `MSG_DESCONECTADO`, `MSG_NAO_CONECTADO`;
- `MSG_SUA_PLANILHA` (com `{url}`);
- `MSG_PRECISA_CONECTAR`, que deve citar `/conectar`.

Não altere as constantes existentes.

### 5. `app/main.py`
- `build_service(settings)`: em modo multiusuário, monte o `BotService` com os componentes
  reais.
  - **Componentes:** `UserRepository` (com cifra das `token_encryption_keys`), `OAuthStateStore`,
    `GoogleOAuthClient`, `CredentialProvider`, `SheetCreator`, `UserSheets`, `SheetRecovery` e
    `ConnectService`.
  - **Banco:** o mesmo `db_path`; chame os `init()`.
  - **Sem service account:** nesse modo, nem `writer` nem `repo` do `ReadAgent` usam a service
    account. Passe `writer=None` e um `ReadAgent` com `repo=None`, porque os registros vêm
    sempre por parâmetro.
- `create_app(settings, service=None)`: em modo multiusuário, inclui
  `build_login_router(LoginDeps(...))` com as mesmas instâncias de repositório e stores. O
  `notify` envia a mensagem pelo `TelegramClient`. Para os testes poderem trocar as
  dependências, aceite também `login_deps: LoginDeps | None = None` (se vier, use-o). Em modo
  dono, as rotas de login **não** existem (404).
- Modo dono: sem nenhuma mudança.

## Fora do escopo
- Memória de conversa e agente conversacional (T30–T32).
- Deploy (T33).

## Subtarefas (uma por sessão)
1. `app/connect.py` e o parâmetro `registros` do `ReadAgent`.
2. `BotService` em modo multiusuário: comandos, confirmação, leitura e callbacks.
3. `build_service`/`create_app` escolhendo o modo e montando o router de login.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T26 python -m pytest tests/acceptance/test_t26_multiusuario_bot.py` passa 100%.
- Os testes de aceite já concluídos (T16, T20, T23, T25, T29) continuam passando.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
