"""Testes unitários do `DeepSeekSummarizer` da T31 (subtarefa 3)."""

import json

import pytest

from app.conversation import Summary, Turn
from app.memory import DeepSeekSummarizer, SummarizerError
from app.prompts import SUMMARY_SYSTEM_PROMPT

TURNS = [
    Turn(id=1, chat_id=111, role="user", text="quanto gastei no mercado?", created_at=1.0),
    Turn(id=2, chat_id=111, role="assistant", text="R$ 420,00", created_at=2.0),
]


class FakeLLM:
    """Cliente fake compatível com `client.chat.completions.create`."""

    def __init__(self, content=None, exc=None, response=None) -> None:
        self.content, self.exc, self.response, self.kwargs = content, exc, response, None
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.kwargs = kw
                if outer.exc is not None:
                    raise outer.exc
                if outer.response is not None:
                    return outer.response
                msg = type("M", (), {"content": outer.content})()
                choice = type("C", (), {"message": msg})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


def summarizer(llm) -> DeepSeekSummarizer:
    return DeepSeekSummarizer(api_key="k", client=llm)


async def test_monta_mensagens_com_resumo_anterior():
    llm = FakeLLM(content=json.dumps({"topico": "mercado"}))
    out = await summarizer(llm).summarize(Summary(topico="antes"), TURNS)

    assert out.topico == "mercado"
    assert llm.kwargs["model"] == "deepseek-flash"
    assert llm.kwargs["temperature"] == 0
    assert llm.kwargs["response_format"] == {"type": "json_object"}
    assert llm.kwargs["messages"][0] == {"role": "system", "content": SUMMARY_SYSTEM_PROMPT}
    user = llm.kwargs["messages"][1]["content"]
    assert "Tópico: antes" in user
    assert "Usuário: quanto gastei no mercado?" in user
    assert "Assistente: R$ 420,00" in user


async def test_sem_resumo_anterior_marca_ausencia():
    llm = FakeLLM(content=json.dumps({"fatos": ["gasto no mercado"]}))
    await summarizer(llm).summarize(None, TURNS)
    assert "(sem resumo anterior)" in llm.kwargs["messages"][1]["content"]


async def test_corta_fatos_em_dez():
    payload = {"fatos": [f"f{i}" for i in range(15)]}
    out = await summarizer(FakeLLM(content=json.dumps(payload))).summarize(None, TURNS)
    assert out.fatos == tuple(f"f{i}" for i in range(10))


async def test_campos_ausentes_ficam_vazios():
    out = await summarizer(FakeLLM(content=json.dumps({"topico": "gastos"}))).summarize(None, TURNS)
    assert out.periodo_em_foco == "" and out.fatos == ()


@pytest.mark.parametrize(
    "llm",
    [
        FakeLLM(content="não é json"),
        FakeLLM(content=json.dumps(["lista"])),
        FakeLLM(content=json.dumps({"fatos": "não é lista"})),
        FakeLLM(content=json.dumps({"topico": 42})),
        FakeLLM(content=None),
        FakeLLM(exc=RuntimeError("timeout")),
        FakeLLM(response=object()),
    ],
)
async def test_respostas_invalidas_viram_summarizer_error(llm):
    with pytest.raises(SummarizerError):
        await summarizer(llm).summarize(None, TURNS)
