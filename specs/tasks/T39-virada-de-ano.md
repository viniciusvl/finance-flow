---
id: T39
title: Virada de ano em compras parceladas (planilha por ano)
branch: feature/T39-virada-de-ano
depends_on: T36
acceptance: tests/acceptance/test_t39_virada_ano.py
allowed_paths:
  - app/annual_sheet.py
  - app/bot.py
  - app/messages.py
  - app/sheet_picker.py
  - app/telegram_api.py
  - app/template_anual.py
  - app/user_sheets.py
  - app/users.py
  - tests/
  - specs/
  - docs/
  - README.md
  - CHANGELOG.md
---

# T39 — Virada de ano (planilha por ano)

## Objetivo
Quando uma compra parcelada tem parcelas em outro ano, o bot não escreve tudo na planilha
atual: ele explica a situação, pede aprovação e, se autorizado, **cria a planilha do ano
seguinte** (cópia do modelo atual, com as tabelas de gastos vazias) e grava as parcelas de
cada ano no arquivo certo.

## Motivação
O modelo anual tem 12 abas sem ano (`Jan`…`Dez`) e o dono vai manter **um arquivo por ano**.
Uma compra em dezembro em 6x precisa das parcelas de dezembro no arquivo de 2026 e das de
jan–mai no arquivo de 2027.

## Requisitos
- **Ano da planilha**: `ano_da_planilha(spreadsheet)` lê o ano do título (ex.:
  "2026 - Minhas finanças 2026"). Sem ano no título, o comportamento antigo é mantido.
- **Divisão**: `dividir_parcelas(pagamento)` agrupa `(data, valor)` por ano, usando
  `calcular_parcelas` (ninguém calcula na mão).
- **Escritor**: `TemplateAnualWriter` guarda o ano; se houver parcela em outro ano, levanta
  `ParcelasOutroAno` **sem gravar nada**. `append_parcelas` grava um subconjunto de parcelas
  (usado depois da aprovação).
- **Clonagem**: `AnnualSheetCloner` copia a planilha atual no Drive (`client.copy`), muda o
  título para o ano novo, limpa `K6:Q24` e `K31:Q105` de todas as abas e grava as parcelas
  do ano novo. A cópia preserva fórmulas, listas e layout.
- **Mapa por ano**: tabela `sheets_ano(t_id, ano, sheet_id)`; `set_sheet_ano`/`get_sheet_ano`
  no `UserRepository`. O Picker registra o ano da planilha escolhida.
- **Bot**:
  - ao confirmar uma compra que cruza o ano, mantém o pendente e envia
    `MSG_PARCELAS_OUTRO_ANO` com botões "Criar planilha de {ano}" (`prox:<id>`) / "Agora não";
  - ao aprovar, responde o callback cedo ("Criando a planilha de {ano}…"), grava as parcelas
    do ano atual na planilha atual, cria/reutiliza a do ano seguinte e grava as demais;
    em falha, mantém o pendente e avisa;
  - sucesso apaga o pendente e mostra a confirmação com o link da planilha nova (ou da
    existente);
  - `/criar_planilha` no modelo anual cria a cópia do ano seguinte (em vez da planilha plana);
  - confirmação por texto ("sim") segue o mesmo caminho.
- Nada muda no modelo antigo nem para quem não tem ano no título.

## Subtarefas
1. Divisão por ano e ano da planilha
2. `ParcelasOutroAno` + `append_parcelas` no escritor
3. `AnnualSheetCloner` e mapa `sheets_ano`
4. Fluxo do bot (aviso, aprovação, criação, gravação e `/criar_planilha`)
5. Testes e documentação

## Critérios de aceite
1. `tests/acceptance/test_t39_virada_ano.py` passa.
2. Compra de R$ 3.000 em 6x em dezembro/2026 grava 1 parcela em 2026 e 5 na planilha de 2027.
3. O bot pede aprovação antes de criar a planilha do ano seguinte.
4. `/criar_planilha` cria a cópia do ano seguinte no modelo anual.
5. `python -m pytest -q` e `ruff check .` verdes.
