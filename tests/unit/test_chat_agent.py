"""Testes unitários extras do agente conversacional (T32, subtarefa 1)."""

import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.chat_agent import ChatAgent
from app.memory import Context
from app.queries import Registro

NOW = datetime(2026, 10, 9, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

REGISTROS = [
    Registro(date(2026, 9, 3), Decimal("50"), categoria="saúde", descricao="Farmácia"),
    Registro(date(2026, 10, 1), Decimal("420"), categoria="mercado", descricao="Assaí"),
    Registro(
        date(2026, 10, 5),
        Decimal("100"),
        categoria="compras",
        metodo_pagamento="credito_parcelado",
        quant_parcelas=2,
        descricao="Fone",
    ),
]


def _call(cid, name, args):
    fn = type("F", (), {"name": name, "arguments": json.dumps(args)})()
    return type("TC", (), {"id": cid, "type": "function", "function": fn})()


def tool_step(*calls):
    return {"tool_calls": [_call(f"c{i}", n, a) for i, (n, a) in enumerate(calls)], "content": None}


def text_step(content):
    return {"tool_calls": None, "content": content}


class ScriptLLM:
    def __init__(self, steps=(), exc=None):
        self.steps, self.exc, self.requests = list(steps), exc, []
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
                outer.last_kwargs = kw
                if outer.exc:
                    raise outer.exc
                step = outer.steps.pop(0) if outer.steps else text_step("ok")
                msg = type("M", (), dict(step, role="assistant"))()
                choice = type("C", (), {"message": msg, "finish_reason": "stop"})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


class Loader:
    def __init__(self, registros=REGISTROS):
        self.registros, self.calls = registros, 0

    async def __call__(self):
        self.calls += 1
        return list(self.registros)


def agent(llm, **kw):
    return ChatAgent(api_key="k", client=llm, **kw)


def tool_results(llm):
    return [
        json.loads(m["content"])
        for m in llm.requests[-1]
        if isinstance(m, dict) and m.get("role") == "tool"
    ]


@pytest.fixture
def contexto_vazio():
    return Context(summary=None, recent=())


async def test_parametros_da_chamada_ao_llm(contexto_vazio):
    llm = ScriptLLM([text_step("oi")])
    await agent(llm, max_steps=2).answer("oi", NOW, contexto_vazio, Loader())
    assert llm.last_kwargs["model"] == "deepseek-flash"
    assert llm.last_kwargs["temperature"] == 0.3
    assert llm.last_kwargs["tool_choice"] == "auto"
    assert "sexta-feira" in llm.requests[0][0]["content"]


async def test_assistente_serializado_em_dict_simples(contexto_vazio):
    llm = ScriptLLM([tool_step(("ultimos_gastos", {"n": 1})), text_step("ok")])
    await agent(llm).answer("x", NOW, contexto_vazio, Loader())
    assistente = llm.requests[1][2]
    assert assistente["role"] == "assistant"
    assert assistente["tool_calls"] == [
        {
            "id": "c0",
            "type": "function",
            "function": {"name": "ultimos_gastos", "arguments": '{"n": 1}'},
        }
    ]


async def test_ferramenta_desconhecida_nao_le_a_planilha(contexto_vazio):
    llm = ScriptLLM([tool_step(("apagar_tudo", {})), text_step("não posso")])
    loader = Loader()
    await agent(llm).answer("x", NOW, contexto_vazio, loader)
    assert loader.calls == 0
    assert "erro" in tool_results(llm)[0]


async def test_total_por_categoria_e_metodo_formatados(contexto_vazio):
    llm = ScriptLLM(
        [
            tool_step(
                ("total_por_categoria", {"inicio": "2026-10-01", "fim": "2026-10-31"}),
                ("total_por_metodo", {"inicio": "2026-10-01", "fim": "2026-10-31"}),
            ),
            text_step("ok"),
        ]
    )
    await agent(llm).answer("x", NOW, contexto_vazio, Loader())
    por_categoria, por_metodo = tool_results(llm)
    assert por_categoria["por_categoria"]["mercado"] == {"BRL": "R$ 420,00"}
    assert por_metodo["por_metodo"]["credito_parcelado"] == {"BRL": "R$ 100,00"}


async def test_buscar_por_categoria_sem_acento_e_periodo(contexto_vazio):
    llm = ScriptLLM(
        [
            tool_step(("buscar_gastos", {"texto": "SAUDE", "inicio": "2026-09-01"})),
            text_step("ok"),
        ]
    )
    await agent(llm).answer("x", NOW, contexto_vazio, Loader())
    gastos = tool_results(llm)[0]["gastos"]
    assert [g["descricao"] for g in gastos] == ["Farmácia"]


async def test_parcelas_futuras_formatadas(contexto_vazio):
    llm = ScriptLLM([tool_step(("parcelas_futuras", {})), text_step("ok")])
    await agent(llm).answer("x", NOW, contexto_vazio, Loader())
    meses = tool_results(llm)[0]["meses"]
    assert meses == {
        "2026-11": {"BRL": "R$ 50,00"},
        "2026-12": {"BRL": "R$ 50,00"},
    }
