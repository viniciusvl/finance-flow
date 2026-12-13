---
id: T37
title: Conectar uma planilha existente pelo Google Picker
branch: feature/T37-conectar-planilha-existente
depends_on: T36
acceptance: tests/acceptance/test_t37_conectar_planilha.py
allowed_paths:
  - app/bot.py
  - app/config.py
  - app/main.py
  - app/messages.py
  - app/onboarding.py
  - app/sheet_picker.py
  - app/web_login.py
  - tests/
  - specs/
  - docs/
  - README.md
  - CHANGELOG.md
---

# T37 — Conectar planilha existente (Google Picker)

## Objetivo
Permitir que a pessoa escolha uma planilha que já tem no Google Drive em vez de o bot
sempre criar uma nova. A escolha acontece no site do bot com o Google Picker; o backend
valida a planilha (modelo anual ou modelo antigo) e passa a usá-la.

## Motivação
O dono vai usar a planilha anual dele (modelo "Minhas finanças"), que já existe. O fluxo
atual só oferece criar `Controle de gastos`.

## Requisitos
- Configuração nova: `GOOGLE_API_KEY` (API key pública do projeto, Picker habilitado) e
  `GOOGLE_PROJECT_NUMBER` (opcional, `AppId` do Picker).
- `app/sheet_picker.py`:
  - `extrair_sheet_id(texto)` aceita URL do Google Sheets ou ID puro;
  - `SheetPickerService.link(t_id)` cria uma sessão de uso único e devolve
    `{base_path}/planilha/escolher?s=...`;
  - `SheetPickerService.selecionar(t_id, sheet_id)` abre a planilha com o token da pessoa,
    detecta o layout, grava `users.set_sheet`, esquece o cache de `UserSheets` e devolve o
    layout; planilha sem acesso/formato desconhecido levanta `SheetInvalida`.
- Rotas do site:
  - `GET /planilha/escolher?s=` (sessão válida) renderiza o Picker; sem
    `GOOGLE_CLIENT_ID`/`GOOGLE_API_KEY` responde 503 explicando que não está configurado;
  - `POST /planilha/selecionar` consome a sessão, valida a escolha, avisa a pessoa no
    Telegram (`MSG_PLANILHA_CONECTADA`) e mostra a confirmação; planilha inválida responde
    400 com um link novo para tentar outra;
  - a tela `/planilha/nova` ganha o link "Usar uma planilha existente".
- Comando `/usar_planilha` (alias `/usar-planilha`) no bot: sem conta Google pede
  `/google`; senão envia o link do Picker. Entra no menu (`setMyCommands`).
- O Picker no navegador usa `google.accounts.oauth2` (scope `drive.file`) e
  `google.picker.PickerBuilder`; o ID escolhido é enviado por formulário POST.

## Subtarefas
1. Configuração e serviço do Picker (link, validação, vínculo)
2. Rotas e tela do Picker no site
3. Comando `/usar_planilha` e menu
4. Testes e documentação (README/deploy)

## Critérios de aceite
1. `tests/acceptance/test_t37_conectar_planilha.py` passa.
2. Escolher uma planilha válida grava o `sheet_id` e avisa no Telegram com o link.
3. Planilha sem acesso ou fora dos modelos responde erro e permite escolher outra.
4. `/usar_planilha` envia o link do Picker para quem já conectou o Google.
5. `python -m pytest -q` e `ruff check .` verdes.
