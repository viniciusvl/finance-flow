"""Testes unitários da revisão da T32: timeout, loader, argumentos e resposta do agente."""

import asyncio
import json
import logging
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app import messages as M
from app.chat_agent import ChatAgent, ChatError
from app.memory import Context
from app.queries import ReadError, Registro

NOW = datetime(2026, 10, 9, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

REGISTROS = [
    Registro(date(2026, 9, 3), Decimal("50"), categoria="saúde", descricao="Farmácia"),
    Registro(date(2026, 10, 1), Decimal("420"), categoria="mercado", descricao="Assaí"),
    Registro(date(2026, 10, 5), Decimal("100"), categoria="compras", descricao="Fone"),
]


def _call(cid, name, args):
    fn = type("F", (), {"name": name, "arguments": json.dumps(args)})()
    return type("TC", (), {"id": cid, "type": "function", "function": fn})()


def tool_step(*calls):
    return {"tool_calls": [_call(f"c{i}", n, a) for i, (n, a) in enumerate(calls)], "content": None}


def text_step(content):
    return {"tool_calls": None, "content": content}


class ScriptLLM:
    """Cliente fake que devolve passos do roteiro ou levanta a exceção configurada."""

    def __init__(self, steps=(), exc=None, atraso=0.0):
        self.steps = list(steps)
        self.exc = exc
        self.atraso = atraso
        self.requests = []
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
                outer.last_kwargs = kw
                if outer.atraso:
                    await asyncio.sleep(outer.atraso)
                if outer.exc:
                    raise outer.exc
                step = outer.steps.pop(0) if outer.steps else text_step("ok")
                msg = type("M", (), dict(step, role="assistant"))()
                choice = type("C", (), {"message": msg, "finish_reason": "stop"})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


class Loader:
    def __init__(self, registros=REGISTROS, exc=None):
        self.registros = registros
        self.exc = exc
        self.calls = 0

    async def __call__(self):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return list(self.registros)


def agent(llm, **kw):
    return ChatAgent(api_key="k", client=llm, **kw)


def contexto_vazio():
    return Context(summary=None, recent=())


def tool_results(llm):
    return [
        json.loads(m["content"])
        for m in llm.requests[-1]
        if isinstance(m, dict) and m.get("role") == "tool"
    ]


async def test_loader_no_maximo_uma_vez_com_varias_ferramentas():
    llm = ScriptLLM(
        [
            tool_step(
                ("total_periodo", {"inicio": "2026-10-01", "fim": "2026-10-31"}),
                ("parcelas_futuras", {}),
                ("buscar_gastos", {"texto": "farmacia"}),
            ),
            text_step("ok"),
        ]
    )
    loader = Loader()
    await agent(llm).answer("x", NOW, contexto_vazio(), loader)
    assert loader.calls == 1


async def test_loader_sem_ferramenta_nao_le_a_planilha():
    loader = Loader()
    await agent(ScriptLLM([text_step("oi")])).answer("oi", NOW, contexto_vazio(), loader)
    assert loader.calls == 0


async def test_excecao_do_loader_propaga_sem_mudanca():
    erro = ReadError("planilha fora do ar")
    llm = ScriptLLM([tool_step(("ultimos_gastos", {"n": 1}))])
    with pytest.raises(ReadError) as info:
        await agent(llm).answer("x", NOW, contexto_vazio(), Loader(exc=erro))
    assert info.value is erro


@pytest.mark.parametrize(
    "chamada",
    [
        ("total_periodo", {"inicio": "ontem", "fim": "2026-10-31"}),
        ("ultimos_gastos", {"n": 0}),
        ("ultimos_gastos", {"n": 51}),
        ("buscar_gastos", {"texto": "   "}),
        ("ferramenta_inexistente", {}),
    ],
)
async def test_argumento_invalido_volta_como_erro(chamada):
    llm = ScriptLLM([tool_step(chamada), text_step("desculpe")])
    out = await agent(llm).answer("x", NOW, contexto_vazio(), Loader())
    assert out == "desculpe"
    assert "erro" in tool_results(llm)[0]


async def test_log_de_argumento_invalido_nao_expoe_o_valor(caplog):
    llm = ScriptLLM([tool_step(("ultimos_gastos", {"n": 9999})), text_step("ok")])
    with caplog.at_level(logging.INFO, logger="app.chat_agent"):
        await agent(llm).answer("x", NOW, contexto_vazio(), Loader())
    texto = caplog.text
    assert "ultimos_gastos" in texto
    assert "ChamadaInvalida" in texto
    assert "9999" not in texto


async def test_resposta_vazia_vira_mensagem_padrao():
    out = await agent(ScriptLLM([text_step("")])).answer("x", NOW, contexto_vazio(), Loader())
    assert out == M.MSG_LEITURA_NAO_SUPORTADA


async def test_resposta_escapada_para_html():
    out = await agent(ScriptLLM([text_step("<b>R$ 10</b> & pronto")])).answer(
        "x", NOW, contexto_vazio(), Loader()
    )
    assert out == "&lt;b&gt;R$ 10&lt;/b&gt; &amp; pronto"


async def test_estouro_de_passos_vira_mensagem_de_falha():
    passos = [tool_step(("parcelas_futuras", {}))] * 10
    out = await agent(ScriptLLM(passos), max_steps=2).answer("x", NOW, contexto_vazio(), Loader())
    assert out == M.MSG_CHAT_FALHOU


async def test_excecao_do_cliente_vira_chat_error():
    with pytest.raises(ChatError):
        await agent(ScriptLLM(exc=RuntimeError("down"))).answer(
            "x", NOW, contexto_vazio(), Loader()
        )


async def test_timeout_do_llm_vira_chat_error():
    with pytest.raises(ChatError):
        await agent(ScriptLLM([text_step("tarde demais")], atraso=0.2), timeout=0.01).answer(
            "x", NOW, contexto_vazio(), Loader()
        )


def test_cliente_real_usa_timeout_e_retry_curtos():
    agente = ChatAgent(api_key="k")
    assert agente.timeout == 30
    assert agente.client.timeout == 30
    assert agente.client.max_retries == 1
