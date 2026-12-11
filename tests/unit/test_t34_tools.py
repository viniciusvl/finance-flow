"""Testes unitários das saídas das ferramentas do agente (T34): formatadas e com `texto`."""

import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.chat_agent import ChatAgent
from app.memory import Context
from app.queries import Registro

NOW = datetime(2026, 10, 20, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

REGISTROS = [
    Registro(date(2026, 9, 3), Decimal("100.005"), categoria="mercado", descricao="Assaí"),
    Registro(date(2026, 9, 10), Decimal("50"), categoria="saúde", descricao="Farmácia"),
    Registro(
        date(2026, 10, 1),
        Decimal("250"),
        categoria="mercado",
        metodo_pagamento="credito_parcelado",
        quant_parcelas=2,
        descricao="Atacadão",
    ),
    Registro(date(2026, 10, 6), Decimal("20"), moeda="USD", categoria="assinatura"),
]
P = {"inicio": "2026-09-01", "fim": "2026-09-30"}
P2 = {
    "inicio_a": "2026-09-01",
    "fim_a": "2026-09-30",
    "inicio_b": "2026-10-01",
    "fim_b": "2026-10-31",
}


def _call(cid, name, args):
    fn = type("F", (), {"name": name, "arguments": json.dumps(args)})()
    return type("TC", (), {"id": cid, "type": "function", "function": fn})()


class LLM:
    def __init__(self, nome, args):
        self.passos = [
            {"tool_calls": [_call("c0", nome, args)], "content": None},
            {"tool_calls": None, "content": "ok"},
        ]
        self.requests = []
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
                msg = type("M", (), dict(outer.passos.pop(0), role="assistant"))()
                choice = type("C", (), {"message": msg, "finish_reason": "stop"})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


async def rodar(nome, args, registros=REGISTROS):
    llm = LLM(nome, args)

    async def loader():
        return list(registros)

    await ChatAgent(api_key="x", client=llm).answer(
        "pergunta", NOW, Context(summary=None, recent=()), loader
    )
    tool = next(m for m in llm.requests[1] if m.get("role") == "tool")["content"]
    return json.loads(tool)


def sem_numero_cru(valor):
    if isinstance(valor, dict):
        return all(sem_numero_cru(v) for v in valor.values())
    if isinstance(valor, list):
        return all(sem_numero_cru(v) for v in valor)
    return not isinstance(valor, (float, Decimal))


CASOS = [
    ("total_periodo", P),
    ("total_periodo", {**P, "categorias": ["mercado", "saúde"]}),
    ("total_por_categoria", P),
    ("total_por_metodo", P),
    ("ultimos_gastos", {"n": 3}),
    ("parcelas_futuras", {}),
    ("buscar_gastos", {"texto": "farmacia"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("nome,args", CASOS)
async def test_toda_ferramenta_devolve_texto_e_nenhum_numero_cru(nome, args):
    dados = await rodar(nome, args)
    assert isinstance(dados.get("texto"), str) and dados["texto"]
    assert sem_numero_cru(dados)


@pytest.mark.asyncio
@pytest.mark.parametrize("nome,args", CASOS)
async def test_periodo_sem_dados_tem_texto(nome, args):
    dados = await rodar(nome, args, registros=[])
    assert dados["texto"] and sem_numero_cru(dados)


@pytest.mark.asyncio
async def test_total_periodo_texto_e_arredondamento_half_up():
    dados = await rodar("total_periodo", P)
    assert dados["total"] == {"BRL": "R$ 150,01"}
    assert dados["texto"] == "De 2026-09-01 a 2026-09-30 você gastou R$ 150,01."


@pytest.mark.asyncio
async def test_total_periodo_varias_moedas_e_vazio():
    dados = await rodar("total_periodo", {"inicio": "2026-10-01", "fim": "2026-10-31"})
    assert dados["texto"] == "De 2026-10-01 a 2026-10-31 você gastou R$ 250,00 + US$ 20,00."
    vazio = await rodar("total_periodo", {"inicio": "2025-01-01", "fim": "2025-01-31"})
    assert vazio["total"] == {} and "não há gastos" in vazio["texto"]


@pytest.mark.asyncio
async def test_buscar_gastos_nao_usa_mais_texto_para_eco_da_busca():
    dados = await rodar("buscar_gastos", {"texto": "Farmacia"})
    assert dados["busca"] == "Farmacia"
    assert "Farmácia" in dados["texto"] and "R$ 50,00" in dados["texto"]


@pytest.mark.asyncio
async def test_ultimos_gastos_texto_mostra_parcelas():
    dados = await rodar("ultimos_gastos", {"n": 2})
    assert "R$ 250,00" in dados["texto"] and "2x" in dados["texto"]
