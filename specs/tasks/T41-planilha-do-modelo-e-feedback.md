---
id: T41
title: Planilha criada a partir do modelo do dono e feedback sempre
branch: feature/T41-planilha-do-modelo
depends_on: T36, T39, T40
acceptance: tests/acceptance/test_t41_planilha_do_modelo.py
allowed_paths:
  - app/
  - tests/
  - deploy/
  - .github/workflows/deploy.yml
  - docs/
  - README.md
  - CHANGELOG.md
---

# T41 — Planilha do modelo e feedback sempre

Implementada pelo Claude a pedido do dono (sem executor DeepSeek).

## Objetivo
1. "Criar planilha" gera uma **cópia fiel** da planilha modelo do dono (abas, fórmulas,
   formatação, validações e gráficos), e não mais a aba simples "Gastos".
2. O nome do arquivo segue o padrão **"ANO - Controle de gastos"** (ex.: "2027 - Controle de
   gastos"), também na planilha do ano seguinte (T39).
3. A pessoa **sempre** recebe uma resposta: "criando…", sucesso ou erro. Nenhuma falha fica
   em silêncio.

## Motivação
- A planilha criada não tinha nada a ver com o modelo usado pelo dono.
- Ao criar a planilha, o bot não respondeu nada. Na verdade, o banco estava somente leitura
  no servidor (o deploy extraía `data/` como root) e o erro era engolido sem aviso.

## Requisitos
- `SHEET_TEMPLATE_ID` (GitHub Secret): ID da planilha modelo, que precisa estar com link
  público. O arquivo do modelo **não** vai para o repositório (é público e o modelo pode ter
  dados pessoais ou ser um produto de terceiros).
- Criação: baixa o modelo como `.xlsx` (com cache de 1 h), envia ao Drive da pessoa como
  Google Sheets (upload multipart com conversão; o escopo `drive.file` basta porque o arquivo
  é criado pelo app), grava o `sheet_id` e limpa as áreas de preenchimento de Jan…Dez:
  `G5:I15`, `G20:I25`, `I30:I35`, `B29:B40`, `K6:Q24` e `K31:Q105`.
- Sem `SHEET_TEMPLATE_ID`, mantém o layout simples (compatibilidade).
- Feedback: `/criar_planilha` e o botão da página avisam "criando…" antes de começar e o
  resultado no fim. Qualquer exceção ao criar vira mensagem de falha. Qualquer exceção ao
  processar um update vira `MSG_ERRO_INESPERADO` no chat.
- Deploy: a extração não toca em `data/`, `secrets/` e `.env` e não herda o dono root;
  `data/` fica com o uid 1000 (usuário do container).

## Critérios de aceite
1. `tests/acceptance/test_t41_planilha_do_modelo.py` passa.
2. As suítes da T23 e da T39 continuam passando (ajustadas para o feedback e o nome novos).
3. `python -m pytest -q`, `ruff check .` e `ruff format --check .` verdes.

## Subtarefas
- [x] `app/sheet_template.py`: exportar o modelo (xlsx, com cache), montar o corpo multipart, definir os intervalos a limpar e o nome "ANO - Controle de gastos".
- [x] `SheetCreator`: criar a planilha pelo modelo (upload com conversão, `set_sheet` e `batchClear`).
- [x] Avisos de "criando…", sucesso e falha em `/criar_planilha` e na página. Erro inesperado responde a pessoa.
- [x] Deploy: `SHEET_TEMPLATE_ID` nos secrets e a extração do pacote sem mexer em `data/`.
