---
id: T36
title: Planilha no modelo anual (meses, gastos fixos e variáveis)
branch: feature/T36-modelo-anual-de-planilha
depends_on: T25
acceptance: tests/acceptance/test_t36_modelo_anual.py
allowed_paths:
  - app/bot.py
  - app/domain.py
  - app/messages.py
  - app/payment_extractor.py
  - app/prompts.py
  - app/queries.py
  - app/sheet_schema.py
  - app/sheets.py
  - app/template_anual.py
  - app/user_sheets.py
  - tests/
  - specs/
  - docs/
---

# T36 — Modelo anual de planilha

## Objetivo
Suportar planilhas no modelo anual "Minhas finanças": uma aba por mês (`Jan`…`Dez`), com
duas tabelas de gastos em cada aba (gastos fixos em `K5:Q24` e gastos do dia a dia/variáveis
em `K30:Q105`). O bot detecta o layout, grava na tabela de variáveis do mês da compra e lê
todas as abas para consultas, sem mudar o comportamento das planilhas antigas (aba `Gastos`).

## Motivação
O dono vai usar uma planilha anual já existente. O modelo antigo do bot (uma aba plana,
cabeçalho na linha 1) não enxerga esse arquivo. Além disso, compras parceladas precisam
aparecer uma linha por mês (a parcela daquele mês), não o valor cheio da compra.

## Requisitos
- **Detecção de layout** (`app/template_anual.py`): classifica a planilha em `anual`
  (abas `Jan`…`Dez` + cabeçalho `K30:P30`), `flat` (aba do schema com o cabeçalho antigo)
  ou `desconhecido`. Fakes antigos sem `worksheets()` seguem como `flat`.
- **Escrita** (`TemplateAnualWriter`):
  - grava em `K:P` da tabela de variáveis da aba do mês (primeira linha com categoria e
    descrição vazias, de 31 a 105);
  - escolhe a aba pelo mês da data do gasto;
  - compra parcelada: `calcular_parcelas` divide o total e cada parcela vira uma linha na
    aba do mês correspondente (`adicionar_meses`, dia limitado ao fim do mês), com a coluna
    `Parcela` = número total de parcelas;
  - categoria canônica → rótulo do modelo (`Compras gerais`, `Uber/transporte`, etc.);
  - pagamento → rótulo do modelo (`Pix`, `Débito`, `Boleto`, `Dinheiro`, `Cartão 1` para
    crédito à vista/parcelado, `Transferência`, `Outro`);
  - data gravada em ISO (`aaaa-mm-dd`) e valor numérico;
  - idempotência sem coluna de ID: se a 1ª parcela já estiver na aba do mês (mesma data,
    descrição, valor, categoria, pagamento e parcelas), não grava de novo.
- **Leitura** (`TemplateAnualRepository`): lê as duas tabelas de todas as abas, ignora
  linhas sem descrição/inválidas, normaliza categoria e pagamento para as formas canônicas,
  moeda `BRL`, `quant_parcelas=1` (cada linha já é uma parcela) e cache curto.
- **Categorias** (`app/domain.py`, `app/prompts.py`): `Category` ganha as categorias do
  modelo (mercado, moradia, assinaturas, lazer, etc.) mantendo as antigas; o prompt do
  extrator lista as categorias do modelo. Valores antigos (`compras`, `passeios`,
  `hospedagem`) continuam válidos e são mapeados para o rótulo equivalente.
- **Layout não suportado**: `UserSheets` levanta `LayoutNaoSuportado`; o bot responde
  `MSG_PLANILHA_FORMATO` (em conversa, leitura e confirmação).
- **Conexão de planilha existente** (Google Picker) fica na T37.

## Subtarefas
1. Detecção de layout e constantes do modelo anual
2. Escritor com parcelas por mês e idempotência
3. Leitor das tabelas fixa e variável
4. Categorias do modelo no domínio e no prompt
5. Integração no `UserSheets`/bot e testes

## Critérios de aceite
1. `tests/acceptance/test_t36_modelo_anual.py` passa.
2. Compra de R$ 3.000 em 6x vira 6 linhas de R$ 500, uma em cada mês, com `Parcela` 6.
3. Leitura agrega as duas tabelas de todas as abas e normaliza categoria/pagamento.
4. Planilhas antigas continuam funcionando (nenhum teste da T25/T29 quebra).
5. `python -m pytest -q` e `ruff check .` verdes.
