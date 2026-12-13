---
id: T38
title: Corrigir o gasto pendente por texto ou áudio antes de gravar
branch: feature/T38-correcao-pendente
depends_on: T16
acceptance: tests/acceptance/test_t38_correcao_pendente.py
allowed_paths:
  - app/bot.py
  - app/messages.py
  - app/payment_extractor.py
  - app/pending_store.py
  - app/prompts.py
  - tests/
  - specs/
  - docs/
---

# T38 — Correção do gasto pendente

## Objetivo
Depois que o bot manda a mensagem de confirmação (valor, categoria, parcelas, data, forma de
pagamento), a pessoa pode responder por texto ou áudio dizendo o que está errado. O bot
aplica a correção, reenvia a confirmação atualizada e repete até ela aprovar (botão
Confirmar, "sim"/"pode salvar") ou cancelar ("cancela", "deixa pra lá").

## Motivação
Hoje qualquer texto depois da confirmação é tratado como uma mensagem nova e o gasto
pendente fica esquecido. O dono quer corrigir o gasto na conversa, sem precisar cancelar e
mandar tudo de novo.

## Requisitos
- `PendingStore.latest_for_chat(chat_id)`: pendente mais recente ainda válido do chat.
- `PaymentExtractor.corrigir(texto, atual, recebido_em)`: prompt próprio
  (`CORRECTION_SYSTEM_PROMPT`) com o JSON do gasto atual; devolve o objeto **completo**.
  Campos ausentes/null na resposta são preenchidos com os valores atuais; parcelas
  continuam calculadas pela aplicação; `is_pagamento=false` mantém o pendente e pede
  esclarecimento.
- `BotService`, quando existe um pendente do chat e a mensagem não é comando:
  - "cancela"/"deixa pra lá" etc. → apaga o pendente e responde `MSG_CORRECAO_CANCELADA`;
  - "sim"/"pode salvar"/"está certo" etc. → grava direto (mesmos erros de planilha da
    confirmação por botão) e responde o registro;
  - qualquer outro texto/áudio → corrige pelo LLM, apaga o pendente antigo, salva o novo e
    reenvia `format_confirmacao` com os botões;
  - correção sem dados suficientes → responde a pergunta (`MSG_PERGUNTA_*`) e **mantém** o
    pendente;
  - falha do LLM → `MSG_CORRECAO_FALHOU` e mantém o pendente.
- `/novo` também descarta o pendente do chat.
- Áudio passa pelo mesmo caminho (transcrição antes da correção).
- Nada muda no fluxo de confirmação por botão existente.

## Subtarefas
1. `latest_for_chat` no `PendingStore`
2. Prompt e `PaymentExtractor.corrigir` (merge com o gasto atual)
3. Integração no `BotService` (correção, cancelamento, confirmação por texto)
4. Mensagens e testes (texto, áudio, pergunta, falha, store)

## Critérios de aceite
1. `tests/acceptance/test_t38_correcao_pendente.py` passa.
2. Corrigir o valor reenvia a confirmação com o valor novo e um único pendente.
3. Áudio de correção funciona igual ao texto.
4. `sim` grava e `cancela` apaga o pendente.
5. `python -m pytest -q` e `ruff check .` verdes.
