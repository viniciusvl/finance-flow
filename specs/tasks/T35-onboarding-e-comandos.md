---
id: T35
title: Onboarding antes de processar mensagens e menu de comandos do Telegram
branch: feature/T35-onboarding-e-comandos
depends_on: T26
acceptance: tests/acceptance/test_t35_onboarding_comandos.py
allowed_paths:
  - app/bot.py
  - app/main.py
  - app/messages.py
  - app/onboarding.py
  - app/telegram_api.py
  - tests/
  - docs/
---

# T35 — Onboarding + menu de comandos

## Objetivo
Antes de processar qualquer mensagem (texto, voz, roteamento e LLM), verificar se a pessoa
já conectou a conta Google e se já tem planilha. Quem não tem recebe uma mensagem padrão
explicando como funciona, em vez de o bot convidar a mandar gastos ou pedir confirmação de um
registro que não tem onde ser gravado.

Também registrar no Telegram o menu de comandos (`/`), com o nome e a descrição de cada um.

## Motivação
Um usuário sem conta e sem planilha mandou uma mensagem e o bot respondeu como se ele pudesse
registrar gastos (a mensagem de ajuda convida a enviar um gasto). O erro só aparecia depois,
ao confirmar. Além disso, digitar `/` no Telegram não mostrava os comandos existentes.

## Requisitos
- `BotService` recebe `users` (repositório de usuários/tokens/planilhas) e `creator`
  (`SheetCreator`) no modo multiusuário.
- Gate em `_processar_mensagem`, **antes** de transcrição e de qualquer chamada ao LLM:
  - sem tokens do Google → `MSG_ONBOARDING`;
  - com tokens, mas sem `sheet_id` → `MSG_ONBOARDING_SEM_PLANILHA`;
  - com os dois → segue o fluxo normal.
  - Comandos continuam funcionando para quem não está pronto (para poder se conectar/criar).
- Comandos (aceitando `@NomeDoBot`, maiúsculas e argumentos):
  - `/google` (apelido `/conectar`) → link de login;
  - `/criar_planilha` (apelido `/criar-planilha`) → cria a planilha via `ensure_sheet` e
    envia o link; sem conta pede `/google`; falha do Google vira `MSG_CRIAR_PLANILHA_FALHA`;
  - `/planilha` → link ou o que falta para ter uma;
  - `/desconectar`, `/novo`, `/start`, `/help`.
  - Comando desconhecido → onboarding de quem não está pronto; senão `MSG_HELP`.
- `MSG_ONBOARDING` cita `/google` e `/criar_planilha`; `MSG_HELP` cita os comandos novos.
- `TelegramClient.set_my_commands(commands)` chama `setMyCommands`.
- `app/onboarding.py` define os comandos (`COMANDOS_MULTIUSUARIO`, `COMANDOS_DONO`) com
  `command`/`description` válidos (a-z, 0-9, `_`, até 32 caracteres).
- `create_app` registra o menu no startup via `handler.telegram`; falha só gera log
  (o bot continua funcionando).
- Modo dono (sem `sheets`) não muda. Sem `users`/`creator` (fakes antigos), o gate fica
  desligado.

## Não-escopo
- Mudar o fluxo de OAuth/consentimento do Google.
- Novos textos de copy além dos desta task.

## Subtarefas
1. Gate de onboarding no `BotService` (antes de STT, roteador e extrator)
2. Comandos `/google` e `/criar_planilha` (com apelidos) e mensagens padrão
3. Menu de comandos: `app/onboarding.py`, `setMyCommands` e registro no startup
4. Testes de aceite/unitários e documentação

## Critérios de aceite
1. `tests/acceptance/test_t35_onboarding_comandos.py` passa.
2. Usuário sem conta/planilha recebe a mensagem padrão sem chamar roteador, extrator ou STT.
3. `/google` e `/criar_planilha` funcionam nos cenários sem conta, sem planilha e com planilha.
4. Menu registrado com nome + descrição; `setMyCommands` recebe a lista correta.
5. `python -m pytest -q` e `ruff check .` verdes.
