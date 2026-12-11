"""Testes unitários do number_guard e da integração no ChatAgent (T34)."""

import json
import logging
from datetime import date, datetime
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest

from app import messages as M
from app.chat_agent import ChatAgent
from app.memory import Context
from app.number_guard import extrair_numeros, numeros_nao_fundamentados
from app.queries import Registro

NOW = datetime(2026, 10, 20, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))


@pytest.mark.parametrize(
    "texto,esperado",
    [
        ("R$ 35", [D("35")]),
        ("1.234,56 e 1234,56", [D("1234.56"), D("1234.56")]),
        ("+12,5% e -3,0%", [D("12.5"), D("3.0")]),
        ("em 05/10 e 05/10/2026 e 2026-10-05", []),
        ("em 2026-10 foram 3", [D("3")]),
        ("no ano de 2026 e 1900 e 2100", []),
        ("1899 e 2101", [D("1899"), D("2101")]),
        ("R$ 2026,00", [D("2026.00")]),
        ("R$ 2000", [D("2000")]),
        ("1. mercado R$ 10,00\n2) feira R$ 5,00", [D("10.00"), D("5.00")]),
        ("", []),
        ("sem números", []),
    ],
)
def test_extrair_numeros(texto, esperado):
    assert extrair_numeros(texto) == esperado


def test_fundamentado_por_valor_nao_por_formato():
    fontes = ['{"total": 1234.56}', "R$ 40,0%"]
    assert numeros_nao_fundamentados("R$ 1.234,56 (+40,00%)", fontes) == []
    assert numeros_nao_fundamentados("1234,5", fontes) == ["1234,5"]


def test_datas_e_anos_na_resposta_nao_exigem_fonte():
    assert numeros_nao_fundamentados("Em 2026-10-05 e 2026 e 05/10", []) == []


def test_sem_fontes_todo_numero_e_solto():
    assert numeros_nao_fundamentados("foram 3 gastos de R$ 10,50", []) == ["3", "10,50"]


def test_sinal_nao_conta():
    assert numeros_nao_fundamentados("-5,0%", ["+5,0%"]) == []


# --- integração ---------------------------------------------------------------------------------


def _call(name, args):
    fn = type("F", (), {"name": name, "arguments": json.dumps(args)})()
    return type("TC", (), {"id": "c0", "type": "function", "function": fn})()


def tool(name, args):
    return {"tool_calls": [_call(name, args)], "content": None}


def text(c):
    return {"tool_calls": None, "content": c}


class LLM:
    def __init__(self, steps):
        self.steps, self.requests = list(steps), []
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
                msg = type("M", (), dict(outer.steps.pop(0), role="assistant"))()
                return type("R", (), {"choices": [type("C", (), {"message": msg})()]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


async def loader():
    return [Registro(date(2026, 9, 3), D("200"))]


def vazio():
    return Context(summary=None, recent=())


P = {"inicio": "2026-09-01", "fim": "2026-09-30"}


@pytest.mark.asyncio
async def test_correcao_funciona_na_segunda_tentativa(caplog):
    llm = LLM([tool("total_periodo", P), text("R$ 999,99"), text("Foram R$ 200,00.")])
    with caplog.at_level(logging.INFO):
        out = await ChatAgent(api_key="x", client=llm).answer("q", NOW, vazio(), loader)
    assert out == "Foram R$ 200,00."
    assert caplog.text.count("chat.numero_nao_fundamentado") == 1
    correcao = llm.requests[2][-1]
    assert correcao["role"] == "system" and "999,99" in correcao["content"]


@pytest.mark.asyncio
async def test_sem_ferramenta_e_numero_inventado_vira_sem_calculo():
    llm = LLM([text("São R$ 5,00"), text("São R$ 6,00")])
    out = await ChatAgent(api_key="x", client=llm).answer("q", NOW, vazio(), loader)
    assert out == M.MSG_CHAT_SEM_CALCULO


@pytest.mark.asyncio
async def test_numero_da_pergunta_e_do_contexto_e_fundamentado():
    from app.conversation import Turn

    ctx = Context(
        summary=None,
        recent=(
            Turn(id=1, chat_id=1, role="assistant", text="Você gastou R$ 77,00", created_at=NOW),
        ),
    )
    llm = LLM([text("Os R$ 77,00 de antes, em 3 meses.")])
    out = await ChatAgent(api_key="x", client=llm).answer("e em 3 meses?", NOW, ctx, loader)
    assert out == "Os R$ 77,00 de antes, em 3 meses."


@pytest.mark.asyncio
async def test_log_nao_vaza_numero_nem_texto(caplog):
    llm = LLM([text("São R$ 5,00"), text("São R$ 6,00")])
    with caplog.at_level(logging.DEBUG):
        await ChatAgent(api_key="x", client=llm).answer("q", NOW, vazio(), loader)
    assert "5,00" not in caplog.text and "6,00" not in caplog.text and "São" not in caplog.text
    assert "quantidade=1" in caplog.text


@pytest.mark.asyncio
async def test_fallback_junta_textos_de_varias_ferramentas():
    llm = LLM(
        [
            tool("total_periodo", P),
            tool("contar_gastos", P),
            text("tudo 1,23"),
            text("tudo 4,56"),
        ]
    )
    out = await ChatAgent(api_key="x", client=llm).answer("q", NOW, vazio(), loader)
    assert "R$ 200,00" in out and "Foram 1 gasto(s)" in out and "\n" in out


@pytest.mark.asyncio
async def test_correcao_e_um_passo_alem_de_max_steps():
    llm = LLM([tool("total_periodo", P), text("R$ 9,99"), text("Foram R$ 200,00.")])
    out = await ChatAgent(api_key="x", client=llm, max_steps=2).answer("q", NOW, vazio(), loader)
    assert out == "Foram R$ 200,00."


@pytest.mark.parametrize(
    "resposta",
    [
        "Em 5 de outubro você gastou R$ 35,00.",
        "De 1 a 31 de outubro: R$ 35,00.",
        "Dia 5: R$ 35,00.",
        "Em 10/2026 foram R$ 35,00.",
    ],
)
def test_datas_pt_br_fundamentadas_por_data_iso_na_fonte(resposta):
    fonte = '{"inicio": "2026-10-01", "fim": "2026-10-31", "d": "2026-10-05", "texto": "R$ 35,00"}'
    assert numeros_nao_fundamentados(resposta, [fonte]) == []


def test_data_iso_nao_afrouxa_valor_monetario():
    fonte = "2026-10-05 R$ 35,00"
    assert numeros_nao_fundamentados("Foram R$ 36,00 e R$ 7,00.", [fonte]) == ["36,00", "7,00"]
    assert numeros_nao_fundamentados("Dia 6", [fonte]) == ["6"]


@pytest.mark.asyncio
async def test_resposta_com_numero_sem_ferramenta_cai_no_fallback():
    llm = LLM([text("R$ 10"), text("R$ 10")])
    out = await ChatAgent(api_key="x", client=llm).answer("q", NOW, vazio(), loader)
    assert out == M.MSG_CHAT_SEM_CALCULO


@pytest.mark.asyncio
async def test_fallback_nao_escapa_aspas():
    registros = [Registro(date(2026, 9, 3), D("5"), descricao="Dom's")]

    async def ld():
        return registros

    llm = LLM([tool("buscar_gastos", {"texto": "dom"}), text("R$ 1,11"), text("R$ 1,11")])
    out = await ChatAgent(api_key="x", client=llm).answer("q", NOW, vazio(), ld)
    assert "Dom's" in out and "&#x27;" not in out
