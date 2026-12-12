"""Aceite da T34: ferramentas de cálculo. Spec: specs/tasks/T34-ferramentas-calculo.md"""

import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.queries import Registro

pytestmark = pytest.mark.task("T34")

NOW = datetime(2026, 10, 20, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

REGISTROS = [
    Registro(date(2026, 9, 3), Decimal("100"), categoria="mercado", descricao="Assaí"),
    Registro(date(2026, 9, 10), Decimal("50"), categoria="saúde", descricao="Farmácia"),
    Registro(date(2026, 9, 20), Decimal("50"), categoria="mercado", descricao="Feira"),
    Registro(
        date(2026, 10, 1),
        Decimal("250"),
        categoria="mercado",
        metodo_pagamento="pix",
        descricao="Atacadão",
    ),
    Registro(date(2026, 10, 5), Decimal("30"), categoria="transporte", descricao="Uber"),
    Registro(date(2026, 10, 6), Decimal("20"), moeda="USD", categoria="assinatura"),
]

SET = (date(2026, 9, 1), date(2026, 9, 30))
OUT = (date(2026, 10, 1), date(2026, 10, 31))


# --- Funções puras ------------------------------------------------------------------------------


def test_total_periodo_aceita_lista_de_categorias():
    from app.queries import total_periodo

    totais = total_periodo(REGISTROS, *SET, categoria=["mercado", "saúde"])
    assert totais == {"BRL": Decimal("200")}
    assert total_periodo(REGISTROS, *SET, categoria="mercado") == {"BRL": Decimal("150")}


def test_comparar_periodos():
    from app.queries import comparar_periodos

    comp = comparar_periodos(REGISTROS, SET, OUT)
    brl = comp["BRL"]
    assert (brl.total_a, brl.total_b) == (Decimal("200"), Decimal("280"))
    assert brl.diferenca == Decimal("80")
    assert brl.variacao_percentual == Decimal("40.0")
    usd = comp["USD"]
    assert (usd.total_a, usd.total_b, usd.diferenca) == (Decimal("0"), Decimal("20"), Decimal("20"))
    assert usd.variacao_percentual is None


def test_comparar_periodos_com_filtro():
    from app.queries import comparar_periodos

    comp = comparar_periodos(REGISTROS, SET, OUT, categoria="mercado")
    assert comp["BRL"].diferenca == Decimal("100")
    assert comp["BRL"].variacao_percentual == Decimal("66.7")


def test_media_por_periodo():
    from app.queries import media_por_periodo

    # 30 dias, 200 BRL → 6,67/dia; 5 semanas (ceil(30/7)) → 40,00; 1 mês → 200,00
    assert media_por_periodo(REGISTROS, *SET, "dia") == {"BRL": Decimal("6.67")}
    assert media_por_periodo(REGISTROS, *SET, "semana") == {"BRL": Decimal("40.00")}
    assert media_por_periodo(REGISTROS, *SET, "mes") == {"BRL": Decimal("200.00")}
    # dois meses tocados: (200 + 280) / 2 = 240
    media = media_por_periodo(REGISTROS, date(2026, 9, 1), date(2026, 10, 31), "mes")
    assert media["BRL"] == Decimal("240.00")
    assert media["USD"] == Decimal("10.00")
    with pytest.raises(ValueError):
        media_por_periodo(REGISTROS, *SET, "ano")


def test_maiores_gastos():
    from app.queries import maiores_gastos

    top = maiores_gastos(REGISTROS, *SET, 2)
    assert [r.descricao for r in top] == ["Assaí", "Feira"]  # empate 50: data mais recente


def test_contar_gastos():
    from app.queries import contar_gastos

    n, ticket = contar_gastos(REGISTROS, *OUT)
    assert n == 3
    assert ticket == {"BRL": Decimal("140.00"), "USD": Decimal("20.00")}


def test_participacao_por_categoria():
    from app.queries import participacao_por_categoria

    part = participacao_por_categoria(REGISTROS, *SET)
    assert part["BRL"] == [
        ("mercado", Decimal("150"), Decimal("75.0")),
        ("saúde", Decimal("50"), Decimal("25.0")),
    ]


def test_evolucao_mensal_inclui_meses_vazios():
    from app.queries import evolucao_mensal

    evo = evolucao_mensal(REGISTROS, date(2026, 8, 1), date(2026, 10, 31))
    assert [item["mes"] for item in evo] == ["2026-08", "2026-09", "2026-10"]
    assert evo[0]["totais"]["BRL"] == Decimal("0")
    assert evo[0]["variacao_percentual"]["BRL"] is None
    assert evo[1]["variacao_percentual"]["BRL"] is None  # base 0
    assert evo[2]["totais"]["BRL"] == Decimal("280")
    assert evo[2]["variacao_percentual"]["BRL"] == Decimal("40.0")


@pytest.mark.parametrize(
    "valor,esperado",
    [
        (Decimal("12.5"), "+12,5%"),
        (Decimal("-3"), "-3,0%"),
        (Decimal("0"), "0,0%"),
        (None, "sem base de comparação"),
    ],
)
def test_format_percentual(valor, esperado):
    from app.queries import format_percentual

    assert format_percentual(valor) == esperado


# --- Verificação de números ---------------------------------------------------------------------


def test_extrair_numeros_ignora_datas_e_anos():
    from app.number_guard import extrair_numeros

    texto = "Em 2026-10-05 e 05/10/2026 você gastou R$ 1.234,56 (+12,5%) em 3 compras em 2026."
    assert sorted(extrair_numeros(texto)) == [Decimal("3"), Decimal("12.5"), Decimal("1234.56")]


def test_numeros_nao_fundamentados():
    from app.number_guard import numeros_nao_fundamentados

    fontes = ['{"total": "R$ 1.234,56", "variacao": "+40,0%"}', "quanto gastei em 3 meses?"]
    assert numeros_nao_fundamentados("Foram R$ 1.234,56, +40,0% em 3 meses.", fontes) == []
    soltos = numeros_nao_fundamentados("Somando dá R$ 1.500,00.", fontes)
    assert len(soltos) == 1 and "1.500,00" in soltos[0]


# --- Ferramentas e agente -----------------------------------------------------------------------


def _call(cid, name, args):
    fn = type("F", (), {"name": name, "arguments": json.dumps(args)})()
    return type("TC", (), {"id": cid, "type": "function", "function": fn})()


def tool_step(*calls):
    return {"tool_calls": [_call(f"c{i}", n, a) for i, (n, a) in enumerate(calls)], "content": None}


def text_step(content):
    return {"tool_calls": None, "content": content}


class ScriptLLM:
    def __init__(self, steps=()):
        self.steps, self.requests = list(steps), []
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
                step = outer.steps.pop(0) if outer.steps else text_step("ok")
                msg = type("M", (), dict(step, role="assistant"))()
                choice = type("C", (), {"message": msg, "finish_reason": "stop"})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


async def _loader():
    return list(REGISTROS)


def _empty_context():
    from app.memory import Context

    return Context(summary=None, recent=())


def test_tools_novas_presentes():
    from app.chat_agent import TOOLS

    nomes = {t["function"]["name"] for t in TOOLS}
    assert {
        "comparar_periodos",
        "media_por_periodo",
        "maiores_gastos",
        "contar_gastos",
        "participacao_por_categoria",
        "evolucao_mensal",
    } <= nomes
    total = next(t for t in TOOLS if t["function"]["name"] == "total_periodo")
    assert "categorias" in total["function"]["parameters"]["properties"]


def test_prompt_proibe_contas():
    from app.prompts import CHAT_SYSTEM_PROMPT

    assert "NUNCA" in CHAT_SYSTEM_PROMPT and "faz contas" in CHAT_SYSTEM_PROMPT


def _numeros_crus(valor):
    if isinstance(valor, dict):
        return any(_numeros_crus(v) for v in valor.values())
    if isinstance(valor, list):
        return any(_numeros_crus(v) for v in valor)
    return isinstance(valor, float)


@pytest.mark.asyncio
async def test_saida_de_comparar_periodos_e_formatada_com_texto():
    from app.chat_agent import ChatAgent

    args = {"inicio_a": "2026-09-01", "fim_a": "2026-09-30"}
    args |= {"inicio_b": "2026-10-01", "fim_b": "2026-10-31"}
    llm = ScriptLLM([tool_step(("comparar_periodos", args)), text_step("R$ 80,00 a mais")])
    agent = ChatAgent(api_key="x", client=llm)
    await agent.answer("quanto gastei a mais em outubro?", NOW, _empty_context(), _loader)
    saida = next(m for m in llm.requests[1] if m.get("role") == "tool")["content"]
    dados = json.loads(saida)
    assert "texto" in dados and "R$ 80,00" in dados["texto"] and "+40,0%" in dados["texto"]
    assert not _numeros_crus(dados)
    assert "R$ 80,00" in saida


@pytest.mark.asyncio
async def test_numero_inventado_vira_fallback_com_texto_das_ferramentas(caplog):
    from app.chat_agent import ChatAgent

    args = {"inicio": "2026-09-01", "fim": "2026-09-30"}
    llm = ScriptLLM(
        [
            tool_step(("total_periodo", args)),
            text_step("Você gastou R$ 999,99."),
            text_step("Na verdade foram R$ 777,77."),
        ]
    )
    agent = ChatAgent(api_key="x", client=llm)
    with caplog.at_level("INFO"):
        resposta = await agent.answer("quanto gastei em setembro?", NOW, _empty_context(), _loader)
    assert "R$ 200,00" in resposta
    assert "999,99" not in resposta and "777,77" not in resposta
    # houve exatamente uma tentativa de correção (3 chamadas ao LLM)
    assert len(llm.requests) == 3
    assert "chat.numero_nao_fundamentado" in caplog.text
    assert "999" not in caplog.text and "777" not in caplog.text


@pytest.mark.asyncio
async def test_resposta_com_numeros_copiados_passa_direto():
    from app.chat_agent import ChatAgent

    args = {"inicio": "2026-09-01", "fim": "2026-09-30"}
    llm = ScriptLLM([tool_step(("total_periodo", args)), text_step("Em setembro: R$ 200,00.")])
    agent = ChatAgent(api_key="x", client=llm)
    resposta = await agent.answer("quanto gastei em setembro?", NOW, _empty_context(), _loader)
    assert resposta == "Em setembro: R$ 200,00."
    assert len(llm.requests) == 2
