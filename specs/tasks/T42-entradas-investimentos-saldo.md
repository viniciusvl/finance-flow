---
id: T42
title: Entradas, investimentos, saldo após cada registro e lembrete do dia 1
branch: feature/T42-entradas-investimentos-saldo
depends_on: T36, T39, T41
acceptance: tests/acceptance/test_t42_entradas_investimentos.py
allowed_paths:
  - app/
  - tests/
  - specs/
  - docs/
  - CHANGELOG.md
---

# T42 — Entradas, investimentos, saldo e lembrete do dia 1

## Objetivo
O bot entende **cinco tipos de mensagem** e grava cada um no lugar certo da planilha modelo
(layout anual, T36/T41). Depois de cada registro aprovado, ele mostra o saldo do mês e o total
investido no ano. Todo dia 1, às 9h de Brasília, ele pergunta se a pessoa tem entradas para
registrar.

## Os tipos (roteador Jev + fallback)
| Intenção | O que é | Onde grava (aba do mês: Jan…Dez) |
|---|---|---|
| `escrita` (gasto) | dinheiro que saiu: compra, conta, parcela | já existe (K6:Q24 / K31:Q105) |
| `entrada` | dinheiro que **entrou na conta** naquele dia: salário, pix recebido, venda, reembolso | "Fontes de renda (entradas)": G5:I15 (G=Data, H=Descrição, I=Valor) |
| `investimento` | valor que a pessoa **separa da entrada** para guardar ou investir no mês ("guardei 200 na caixinha", "investi 500 no Tesouro", "coloquei 300 na poupança") | "Quanto vou guardar/investir?": G20:I24 (G=Local, I=Valor) |
| `leitura` (análise) | pergunta sobre a planilha: totais, saldo, quanto investi, maiores gastos | já existe (agente de leitura/chat) |
| `outro` | saudação, dúvida sobre o bot etc. | — |

"Valor guardado" e "investimento" são a **mesma intenção** e vão para a mesma área (pedido do
dono). A aba Metas **não** é usada.

### Instruções do roteador (`app/prompts.py`: `ROUTER_INSTRUCTIONS`, `ROUTER_CRITERIA`, `ROUTER_FALLBACK_SYSTEM_PROMPT`)
Reescrever bem estruturado, com definição + exemplos positivos + contraexemplos para cada
intenção. Deixar claro:
- entrada = dinheiro que chega na conta (recebi, caiu, entrou, salário, me pagaram);
- investimento = valor que sai da entrada do mês para guardar/investir (guardei, investi, apliquei,
  separei, caixinha, poupança, Tesouro, CDB, ações, cripto, reserva). **Não é gasto**;
- gasto = dinheiro gasto/pago; "paguei a fatura" é gasto, "transferi 500 pra minha poupança" é
  investimento, "recebi 500 de reembolso" é entrada;
- leitura = qualquer pergunta sobre o que já está na planilha (inclusive "qual meu saldo?",
  "quanto investi esse ano?").
Ajustar o enum `Intencao` (app/router.py) e todos os lugares que fazem dispatch por intenção.

## Extração (DeepSeek), sempre no padrão brasileiro
- Entrada: `{"is_entrada", "valor" (texto pt-BR "5.000,00"), "descricao", "data" (YYYY-MM-DD|null), "motivo"}`.
- Investimento: `{"is_investimento", "valor" (texto pt-BR), "local" (texto curto), "motivo"}`.
  O prompt recebe a **lista de locais já existentes** no mês ("use exatamente um destes se a
  mensagem se referir a ele; senão, um nome curto novo").
- Valor validado sem IA por `app.numeros_br.valor_do_modelo` (Babel), com a mesma segunda chance
  de `PaymentExtractor._consultar` (reaproveitar/generalizar, sem duplicar a lógica). Dois erros →
  `MSG_VALOR_NAO_INSERIDO`.
- Valor ausente → perguntar o valor (como no gasto).

## Local do investimento: decisão em código (não IA)
Função pura, ex. `escolher_local(sugerido: str, existentes: list[str]) -> str | None` em
`app/template_anual.py` (ou módulo próprio):
- compara normalizando (casefold, sem acentos, espaços colapsados); igual → o existente;
- senão → local novo.
Gravação (`somar_no_local`): se o local existe na aba do mês, **soma em código**
(`Decimal` antigo + novo) e regrava a célula I da mesma linha; se não existe, usa a primeira
linha vazia de G20:I24. Sem linha livre → mensagem clara (PT-BR) listando os locais existentes
e nada é gravado. Ler com `UNFORMATTED_VALUE`.

## Confirmação (igual ao gasto)
Entrada e investimento também passam pelo pendente com botões ✅ Confirmar / ❌ Cancelar. O
pendente guarda o tipo (gasto/entrada/investimento) com serialização em pt-BR (padrão do
`numeros_br`). Texto da prévia, por exemplo:
- "💰 Entrada: Salário · R$ 5.000,00 · 05/01/2027"
- "📈 Investimento: Tesouro Selic · R$ 500,00 (somando aos R$ 1.000,00 que já estão lá → R$ 1.500,00)"

## Saldo depois de cada registro aprovado
Depois de gravar **qualquer** registro (gasto, entrada ou investimento) na planilha anual, a
mensagem de sucesso traz o resumo, lido da planilha logo após a gravação:
```
📊 Resumo de Janeiro
• Entradas: R$ 5.000,00
• Saídas: R$ 1.234,56
• Investido: R$ 500,00
• Saldo atual: R$ 3.265,44
📈 Total investido em 2027: R$ 1.500,00
```
Células: aba do mês B9 (Entradas), C9 (Saídas), D9 (Investido), E9 (Saldo atual);
`Investimentos!O10` (total investido no ano). Ler tudo numa chamada (batchGet,
`UNFORMATTED_VALUE`), formatar com `format_valor`. Se a leitura falhar, confirma sem o resumo
(log de aviso). Fora do layout anual, não mostra o resumo.

## Layout simples (aba "Gastos")
Entrada e investimento exigem a planilha modelo: responder em PT-BR que esse tipo de registro
precisa da planilha do modelo (`/criar_planilha`) e não gravar.

## Lembrete do dia 1
- Todo dia 1 de cada mês, às 09:00 America/Sao_Paulo, mandar para cada pessoa com conta
  Google conectada e planilha:
  "📥 Começou {mês}! Você tem alguma entrada para registrar este mês? É só me mandar, por
  exemplo: <i>recebi 5.000,00 de salário</i>."
- Agendador em background no lifespan do FastAPI (laço assíncrono que acorda a cada poucos
  minutos; relógio injetável para teste). Envia só no dia 1, a partir das 9h.
- **Uma vez por pessoa por mês**, mesmo com reinício do processo: usar a `IdempotencyStore`
  (`app/idempotency.py`) com a chave `lembrete:{t_id}:{AAAA-MM}`. Falha de envio para uma
  pessoa não impede as outras.

## Critérios de aceite
1. Roteador: as novas intenções existem, e o fallback e os critérios do Jev as descrevem com
   exemplos. Há testes de classificação com respostas falsas.
2. "recebi 5.000 de salário" → prévia de entrada → Confirmar → linha em G5:I15 da aba do mês
   (data, descrição, valor) → resposta com o resumo de saldo.
3. "investi 500 no Tesouro" com "Tesouro" já existente na aba do mês com 1.000 → a célula I vira
   1.500 (soma em código), sem linha nova. Com um local novo → primeira linha livre de G20:I24.
   Área cheia → mensagem e nada gravado.
4. `escolher_local` tem testes de normalização (acentos, maiúsculas, espaços).
5. Gasto aprovado no layout anual também mostra o resumo de saldo.
6. Valor fora do padrão brasileiro em entrada ou investimento → segunda chance → aviso.
7. Lembrete: no dia 1 às 9h envia uma vez para cada pessoa elegível, não reenvia após
   reiniciar, não envia em outros dias. Testado com relógio falso.
8. Layout simples: entrada ou investimento respondem que é preciso a planilha modelo.
9. `python -m pytest -q`, `ruff check .` e `ruff format --check .` passando.


## Subtarefas
- [ ] Roteador: intenções `entrada` e `investimento` (enum, `ROUTER_INSTRUCTIONS`, `ROUTER_CRITERIA`, fallback) e dispatch no bot.
- [ ] Extração de entrada e investimento (DeepSeek) com o valor validado por `valor_do_modelo` e a segunda chance generalizada de `PaymentExtractor._consultar`.
- [ ] Modelos `Entrada`/`Investimento` e pendente com o tipo do registro (serialização pt-BR).
- [ ] `escolher_local` (decisão em código) e gravação em G5:I15 / G20:I24 com soma em `Decimal`.
- [ ] Resumo de saldo (B9:E9 do mês + `Investimentos!O10`) após cada registro aprovado no layout anual.
- [ ] Layout simples: entrada/investimento pedem a planilha do modelo.
- [ ] Lembrete do dia 1 às 9h (agendador no lifespan, idempotência `lembrete:{t_id}:{AAAA-MM}`).
- [ ] Testes de aceite e unitários; CHANGELOG.
