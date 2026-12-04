---
id: T25
title: Gravação e leitura na planilha de cada usuário
branch: feature/T25-planilha-por-usuario
depends_on: T22, T24
acceptance: tests/acceptance/test_t25_planilha_por_usuario.py
allowed_paths:
  - app/user_sheets.py
---
## Contexto

Plano multiusuário. Hoje o writer (`PagamentoSheetWriter`) e a leitura (`GastosRepository`)
usam **uma** planilha via conta de serviço. Esta task cria a fábrica que entrega, para cada
`t_id`, o writer e o repositório de leitura **da planilha daquela pessoa**, autenticados com o
access token dela (T22). O bot passa a usar isso na T26; o modo dono atual não muda.

## Requisitos (`app/user_sheets.py`)

- Exceções: `SheetNotCreated(Exception)` (usuário sem `sheet_id`) e
  `SheetMissing(Exception)` (planilha apagada, sem acesso ou sem a aba do schema).
- `gspread_client(access_token) -> gspread.Client` — cliente gspread com
  `google.oauth2.credentials.Credentials(token=access_token)` (fábrica padrão).
- `UserSheets(credentials, repo: UserRepository, schema, client_factory=gspread_client)`:
  - `async writer(t_id) -> PagamentoSheetWriter`
  - `async gastos(t_id) -> GastosRepository`
  - Fluxo comum:
    1. `sheet_id = repo.get_sheet(t_id)`; ausente → `SheetNotCreated`;
    2. `token = await credentials.access_token(t_id)` (`ReconnectRequired` propaga);
    3. se o cache do `t_id` tem o **mesmo** token e `sheet_id` → devolve os **mesmos**
       objetos (o writer mantém o cache de ids; a leitura mantém o cache curto);
    4. senão, em `asyncio.to_thread`: `client_factory(token).open_by_key(sheet_id)
       .worksheet(schema.aba)` e cria **novos** `PagamentoSheetWriter(worksheet, schema)` e
       `GastosRepository(worksheet, schema)` para o cache do `t_id`.
  - `gspread.exceptions.SpreadsheetNotFound`, `gspread.exceptions.WorksheetNotFound` e
    `gspread.exceptions.APIError` com status 403/404 → `SheetMissing` (e o cache do `t_id` é
    descartado).
  - `forget(t_id) -> None` — descarta o cache do `t_id` (usado no `/desconectar`).
- Usuários diferentes nunca compartilham worksheet/writer.

## Fora do escopo
Mudanças no `BotService`/`build_service` (T26), cabeçalho flexível, criação de planilha (T24).

## Subtarefas (uma por sessão)
1. `UserSheets` com cache, erros e `forget`.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T25 python -m pytest tests/acceptance/test_t25_planilha_por_usuario.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
