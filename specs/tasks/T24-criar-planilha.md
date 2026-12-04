---
id: T24
title: Criador da planilha do usuário (Sheets API)
branch: feature/T24-criar-planilha
depends_on: T22
acceptance: tests/acceptance/test_t24_criar_planilha.py
allowed_paths:
  - app/sheet_creator.py
---
## Contexto

Plano multiusuário. Depois do login (T22/T23), o bot cria **no Drive da pessoa** a planilha
"Controle de gastos" no formato de `config/planilha.yaml`. Como o app cria o arquivo, o escopo
`drive.file` já cobre o acesso. Chamadas com `httpx` à Sheets API v4 (sem gspread aqui); nos
testes o Google é simulado com `respx`.

## Requisitos (`app/sheet_creator.py`)

Constantes: `SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"`,
`TITULO_PADRAO = "Controle de gastos"`.

`ENUM_VALORES: dict[str, list[str]]` — valores das listas suspensas por campo do schema:
`categoria` → `[c.value for c in Category]`, `metodo_pagamento` →
`[m.value for m in MetodoPagamento]`, `moeda` → `[c.value for c in Currency]`.

`sheet_url(sheet_id) -> str` → `https://docs.google.com/spreadsheets/d/{sheet_id}/edit`.

`build_create_body(schema, titulo, timezone) -> dict` — corpo do `spreadsheets.create`:
- `properties`: `title=titulo`, `locale="pt_BR"`, `timeZone=timezone`;
- uma aba: `properties.title = schema.aba`,
  `properties.gridProperties = {"frozenRowCount": 1, "columnCount": len(schema.colunas)}`;
- `data[0].startRow = 0`, `data[0].startColumn = 0`, `data[0].rowData[0].values` = uma célula
  por coluna: `{"userEnteredValue": {"stringValue": nome}, "userEnteredFormat":
  {"textFormat": {"bold": True}}}`.

`build_format_requests(schema, sheet_gid) -> list[dict]` — pedidos do `batchUpdate`, um por
coluna que precise (na ordem das colunas); o intervalo de cada um é
`{"sheetId": sheet_gid, "startRowIndex": 1, "startColumnIndex": i, "endColumnIndex": i + 1}`:
- coluna `enum` com campo em `ENUM_VALORES` → `setDataValidation` com
  `rule.condition = {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v}, ...]}`,
  `rule.showCustomUi = True`, `rule.strict = False`;
- `data` → `repeatCell` com `cell.userEnteredFormat.numberFormat =
  {"type": "DATE", "pattern": "dd/mm/yyyy"}` e `fields = "userEnteredFormat.numberFormat"`;
- `moeda` → idem com `{"type": "NUMBER", "pattern": "#,##0.00"}`;
- `inteiro` → idem com `{"type": "NUMBER", "pattern": "0"}`;
- demais tipos: nenhum pedido.

`SheetCreator(credentials, repo: UserRepository, schema, timezone, http: httpx.AsyncClient |
None = None, sleep=asyncio.sleep, titulo=TITULO_PADRAO)` — `credentials` tem
`async access_token(t_id) -> str` (o `CredentialProvider` da T22):
- `async ensure_sheet(t_id) -> tuple[str, bool]`:
  1. se `repo.get_sheet(t_id)` existe → `(sheet_id, False)` **sem** chamar credenciais nem rede;
  2. senão: `access_token`; `POST SHEETS_API` com `build_create_body` e header
     `Authorization: Bearer <token>`; lê `spreadsheetId` e `sheets[0].properties.sheetId`;
  3. **grava logo** `repo.set_sheet(t_id, spreadsheetId)` (evita planilha duplicada se o passo
     seguinte falhar);
  4. `POST {SHEETS_API}/{spreadsheetId}:batchUpdate` com
     `{"requests": build_format_requests(schema, gid)}`;
  5. devolve `(spreadsheetId, True)`.
  - Chamadas simultâneas para o mesmo `t_id` criam **uma** planilha só (`asyncio.Lock` por
    `t_id`).
- Erros: 401 → `ReconnectRequired` (de `app.google_credentials`); 429, 5xx e
  `httpx.TransportError` → `await sleep(1)` e **uma** nova tentativa, depois `SheetsError`
  (de `app.sheets`); outros status → `SheetsError`. Mensagens e logs sem o access token.

## Fora do escopo
Rotas (T23), gravação/leitura por usuário (T25), comandos (T26).

## Subtarefas (uma por sessão)
1. Funções puras (`ENUM_VALORES`, `sheet_url`, `build_create_body`, `build_format_requests`).
2. `SheetCreator` (criação, formatação, lock, erros).

## Critérios de aceite
- `ACCEPTANCE_TASKS=T24 python -m pytest tests/acceptance/test_t24_criar_planilha.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
