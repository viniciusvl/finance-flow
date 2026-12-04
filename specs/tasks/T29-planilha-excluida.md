---
id: T29
title: Planilha excluída — avisar a pessoa e oferecer criar de novo
branch: feature/T29-planilha-excluida
depends_on: T24, T25
acceptance: tests/acceptance/test_t29_planilha_excluida.py
allowed_paths:
  - app/users.py
  - app/user_sheets.py
  - app/sheet_creator.py
  - app/sheet_recovery.py
---
## Contexto

Pendência da revisão da T25 (#78). Se a pessoa **excluir a planilha** do Drive (ou o bot perder
o acesso) depois que ela já foi aberta, hoje o erro aparece na gravação/leitura como
`SheetsError`/`ReadError` genérico. O comportamento desejado pelo dono:

> explicar que a planilha não existe mais (foi excluída) e **perguntar se a pessoa quer
> criar de novo**.

Esta task entrega as peças: **detecção** do erro, **recriação** da planilha e o **serviço de
recuperação** com a mensagem e os botões no Telegram. Ligar isso ao `BotService` (capturar
`SheetMissing` ao confirmar/consultar e rotear os callbacks `planilha:*`) é da T26.

## Requisitos

### 1. `app/users.py`
- `UserRepository.delete_sheet(t_id) -> bool` — apaga só a linha de `sheets`; `True` se existia.

### 2. `app/user_sheets.py`
- `is_sheet_missing_error(exc: BaseException) -> bool` — `True` se `exc` **ou qualquer exceção
  da cadeia** (`__cause__`, depois `__context__`, sem laço infinito) for
  `gspread.exceptions.SpreadsheetNotFound`, `gspread.exceptions.WorksheetNotFound` ou
  `gspread.exceptions.APIError` com status 403 ou 404.
- `UserSheets.append_pagamento(t_id, pagamento, usuario, registrado_em, id_gasto) -> bool`
  (async): obtém o writer (`writer(t_id)`) e chama `append_pagamento` em `asyncio.to_thread`.
- `UserSheets.registros(t_id) -> list[Registro]` (async): obtém `gastos(t_id)` e chama
  `registros()` em `asyncio.to_thread`.
- Nos dois: erro em que `is_sheet_missing_error` é `True` → `forget(t_id)` e
  **`SheetMissing`** (com `from`); demais erros propagam como estão.

### 3. `app/sheet_creator.py`
- `SheetCreator.recreate(t_id) -> str` (async): sob o mesmo lock do `t_id`,
  `repo.delete_sheet(t_id)` e cria uma planilha nova (mesmo fluxo do `ensure_sheet`);
  devolve o novo `sheet_id`. Erros iguais aos do `ensure_sheet`.

### 4. `app/sheet_recovery.py` (novo)
- `CALLBACK_RECRIAR = "planilha:recriar"`, `CALLBACK_MANTER = "planilha:manter"`.
- `planilha_excluida_keyboard() -> dict` — teclado inline com uma linha e dois botões:
  `{"text": "📄 Criar nova planilha", "callback_data": CALLBACK_RECRIAR}` e
  `{"text": "Agora não", "callback_data": CALLBACK_MANTER}`.
- `handles(data: str) -> bool` — `True` só para os dois callbacks acima.
- `SheetRecovery(telegram, creator, user_sheets)`:
  - `async avisar(chat_id)` → `telegram.send_message(chat_id, MSG_PLANILHA_EXCLUIDA,
    reply_markup=planilha_excluida_keyboard())`.
  - `async handle_callback(callback_id, t_id, chat_id, message_id, data)`:
    - `CALLBACK_RECRIAR` → `sheet_id = await creator.recreate(t_id)`;
      `user_sheets.forget(t_id)`;
      `edit_message_text(chat_id, message_id, MSG_PLANILHA_RECRIADA.format(url=sheet_url(sheet_id)))`;
      `answer_callback_query(callback_id, MSG_CALLBACK_PLANILHA_CRIADA)`.
    - `CALLBACK_MANTER` → `edit_message_text(chat_id, message_id, MSG_PLANILHA_NAO_RECRIADA)`;
      `answer_callback_query(callback_id)`.
    - `recreate` levanta `ReconnectRequired` → `edit_message_text(..., MSG_RECONECTAR)` e
      `answer_callback_query(callback_id)`.
    - `recreate` levanta `SheetsError` → **não** edita (os botões ficam para tentar de novo);
      `answer_callback_query(callback_id, MSG_PLANILHA_FALHA_CRIAR)`.
    - outro `data` → `answer_callback_query(callback_id)` e nada mais.
- Textos de `app.messages` (já existem; não altere).

## Fora do escopo
Mudanças no `BotService`/`build_service` e comandos (T26).

## Subtarefas (uma por sessão)
1. `delete_sheet`, `is_sheet_missing_error` e os wrappers de `UserSheets`.
2. `SheetCreator.recreate` e `app/sheet_recovery.py`.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T29 python -m pytest tests/acceptance/test_t29_planilha_excluida.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
