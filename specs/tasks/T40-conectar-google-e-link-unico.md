---
id: T40
title: Comando /conectar_google e link de login único (o novo substitui os anteriores)
branch: feature/T40-conectar-google
depends_on: T35, T37
acceptance: tests/acceptance/test_t40_conectar_google.py
allowed_paths:
  - app/bot.py
  - app/onboarding.py
  - app/messages.py
  - app/oauth_state.py
  - app/web_login.py
  - tests/unit/
  - docs/
  - README.md
---

# T40 — `/conectar_google` e link de login único

## Objetivo
Renomear o comando de login com o Google para `/conectar_google` e fazer com que cada link
novo de login **substitua** os anteriores da mesma pessoa: só o link mais recente funciona.

## Motivação
- O comando `/google` não diz o que faz. O dono pediu `/conectar-google`, mas o Telegram só
  aceita `a-z`, `0-9` e `_` em comandos (`setMyCommands` e o realce do comando na conversa).
  Por isso o nome oficial é `/conectar_google`, e `/conectar-google` é aceito como apelido,
  no mesmo padrão de `/criar_planilha` / `/criar-planilha`.
- Vários textos ainda mandam usar `/conectar` (página "Link expirado", conexão cancelada,
  acesso expirado etc.), enquanto o menu mostra outro comando. Isso confunde.
- Na conversa ficam vários links antigos de login. A pessoa toca num antigo, cai em
  "Link expirado" e não entende o motivo. Com o link único, o link novo é sempre o que vale, e
  a página explica que o antigo foi substituído.

## Requisitos
1. **Comando**
   - `/conectar_google` é o comando oficial de login (gera o link, como `/google` faz hoje).
   - Apelidos que levam ao mesmo comando: `/conectar-google`, `/google`, `/conectar`
     (com `@NomeDoBot`, maiúsculas e argumentos, como os outros comandos).
   - Menu (`COMANDOS_MULTIUSUARIO`): troca `google` por `conectar_google`, mantendo a mesma
     posição e a descrição "Conectar a sua conta Google". `google` sai do menu.
2. **Textos**: todos os textos do bot (`app/messages.py`) e das páginas de login
   (`app/web_login.py`) que mandam a pessoa usar `/google` ou `/conectar` passam a citar
   `/conectar_google`. O `MSG_HELP` cita só `/conectar_google`, sem o "(ou /conectar)".
   O caminho da página web `/conectar?t=...` **não** muda (não é um comando).
3. **Link único**: `OAuthStateStore.create(t_id, verifier)` invalida (marca `used_at`) todos
   os states ainda não usados **da mesma pessoa** antes de inserir o novo, na mesma transação.
   States de outras pessoas não mudam.
4. **Mensagem do link** (`MSG_CONECTAR`): avisa que o link vale por 10 minutos e que só o
   mais recente funciona.
5. **Página "Link expirado"**: explica que o link venceu, já foi usado **ou foi substituído
   por um mais novo**, e manda enviar `/conectar_google` no Telegram para gerar outro.

## Não-escopo
- Mudar o tempo de validade do link (continua 10 minutos).
- Editar ou apagar no Telegram as mensagens com links antigos.
- Mudar o fluxo do OAuth, a tela de consentimento do Google ou as rotas web.

## Subtarefas
1. Link único no `OAuthStateStore.create` (invalida os states abertos da mesma pessoa)
2. Comando `/conectar_google` com apelidos e menu atualizado
3. Textos do bot e das páginas de login citando `/conectar_google`, aviso de validade no link e página "Link expirado" nova
4. Testes unitários e documentação (README/docs que citam `/google` ou `/conectar`)

## Critérios de aceite
1. `tests/acceptance/test_t40_conectar_google.py` passa.
2. As suítes de aceite da T22, T23, T35 e T36 continuam passando (ajustadas na spec para o
   nome novo).
3. Gerar um link novo deixa o anterior da mesma pessoa inválido; o de outra pessoa continua
   válido.
4. Nenhum texto do bot ou das páginas de login cita `/google` ou `/conectar` como comando.
5. `python -m pytest -q`, `ruff check .` e `ruff format --check .` verdes.

## Plano de testes
```bash
python -m pytest tests/acceptance/test_t40_conectar_google.py -q
python -m pytest -q
python -m ruff check . && python -m ruff format --check .
```
