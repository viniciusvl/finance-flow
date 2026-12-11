"""Aceite da T31: compactação do contexto. Spec: specs/tasks/T31-compactacao-contexto.md"""

import json

import pytest

pytestmark = pytest.mark.task("T31")

CHAT = 111


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        self.now += 1
        return self.now


class FakeSummarizer:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def summarize(self, previous, turns):
        from app.conversation import Summary
        from app.memory import SummarizerError

        self.calls.append((previous, [t.text for t in turns]))
        if self.fail:
            raise SummarizerError("llm fora")
        anteriores = previous.fatos if previous else ()
        return Summary(topico="gastos", fatos=anteriores + tuple(t.text for t in turns))


def make(tmp_path, summarizer=None, **kw):
    from app.conversation import ConversationStore
    from app.memory import ConversationMemory

    store = ConversationStore(str(tmp_path / "bot.db"), clock=Clock(), ttl_seconds=10**9)
    store.init()
    params = dict(keep_recent=2, compact_after=4, hard_limit=6, max_context_chars=10_000)
    params.update(kw)
    summarizer = summarizer or FakeSummarizer()
    return ConversationMemory(store, summarizer, **params), store, summarizer


async def falar(memory, n, start=1):
    for i in range(start, start + n):
        await memory.record(CHAT, "user" if i % 2 else "assistant", f"m{i}")


async def test_sem_compactar_ate_o_limite(tmp_path):
    memory, store, summ = make(tmp_path)
    await falar(memory, 4)
    assert summ.calls == []
    ctx = memory.context(CHAT)
    assert ctx.summary is None
    assert [t.text for t in ctx.recent] == ["m1", "m2", "m3", "m4"]


async def test_compacta_mantendo_os_recentes(tmp_path):
    memory, store, summ = make(tmp_path)
    await falar(memory, 5)
    assert summ.calls == [(None, ["m1", "m2", "m3"])]
    assert [t.text for t in store.turns(CHAT)] == ["m4", "m5"]
    assert store.summary(CHAT).fatos == ("m1", "m2", "m3")


async def test_resumo_rolante_usa_o_anterior(tmp_path):
    memory, store, summ = make(tmp_path)
    await falar(memory, 8)
    previous, textos = summ.calls[1]
    assert previous.fatos == ("m1", "m2", "m3")
    assert textos == ["m4", "m5", "m6"]
    assert store.summary(CHAT).fatos == ("m1", "m2", "m3", "m4", "m5", "m6")
    assert [t.text for t in store.turns(CHAT)] == ["m7", "m8"]


async def test_falha_do_resumo_nao_perde_turnos(tmp_path):
    memory, store, summ = make(tmp_path, FakeSummarizer(fail=True))
    await falar(memory, 6)
    assert [t.text for t in store.turns(CHAT)] == [f"m{i}" for i in range(1, 7)]
    assert store.summary(CHAT) is None


async def test_teto_rigido_descarta_os_mais_antigos(tmp_path):
    memory, store, summ = make(tmp_path, FakeSummarizer(fail=True))
    await falar(memory, 9)
    assert [t.text for t in store.turns(CHAT)] == [f"m{i}" for i in range(4, 10)]


async def test_contexto_respeita_orcamento(tmp_path):
    from app.conversation import Summary

    memory, store, _ = make(tmp_path, compact_after=100, max_context_chars=40)
    t = store.add(CHAT, "user", "x" * 5)
    store.compact(CHAT, Summary(topico="abc"), upto_id=t.id)
    for texto in ["a" * 10, "b" * 10, "c" * 10, "d" * 10]:
        await memory.record(CHAT, "user", texto)
    ctx = memory.context(CHAT)
    resumo = len(ctx.summary.to_text())
    total = resumo + sum(len(t.text) for t in ctx.recent)
    assert total <= 40
    assert ctx.recent[-1].text == "d" * 10
    assert [t.text[0] for t in ctx.recent] == ["a", "b", "c", "d"][-len(ctx.recent) :]


async def test_ultimo_turno_sempre_fica(tmp_path):
    memory, _, _ = make(tmp_path, max_context_chars=5)
    await memory.record(CHAT, "user", "uma mensagem bem maior que o orçamento")
    ctx = memory.context(CHAT)
    assert [t.text for t in ctx.recent] == ["uma mensagem bem maior que o orçamento"]


async def test_as_messages(tmp_path):
    memory, _, _ = make(tmp_path)
    await falar(memory, 5)
    msgs = memory.context(CHAT).as_messages()
    assert msgs[0]["role"] == "system"
    assert msgs[0]["content"].startswith("Resumo da conversa até aqui:\n")
    assert "Tópico: gastos" in msgs[0]["content"]
    assert msgs[1:] == [
        {"role": "assistant", "content": "m4"},
        {"role": "user", "content": "m5"},
    ]


async def test_contexto_vazio_e_reset(tmp_path):
    memory, _, _ = make(tmp_path)
    assert memory.context(CHAT).is_empty()
    assert memory.context(CHAT).as_messages() == []
    await falar(memory, 2)
    assert memory.reset(CHAT) is True
    assert memory.context(CHAT).is_empty()


# --- DeepSeekSummarizer -------------------------------------------------------------------------


class FakeLLM:
    def __init__(self, content=None, exc=None):
        self.content, self.exc, self.kwargs = content, exc, None
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.kwargs = kw
                if outer.exc:
                    raise outer.exc
                msg = type("M", (), {"content": outer.content})()
                choice = type("C", (), {"message": msg})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


def _turns(tmp_path):
    from app.conversation import ConversationStore

    store = ConversationStore(str(tmp_path / "s.db"), clock=Clock())
    store.init()
    store.add(CHAT, "user", "quanto gastei no mercado em outubro?")
    store.add(CHAT, "assistant", "R$ 420,00")
    return store.turns(CHAT)


async def test_summarizer_ok(tmp_path):
    from app.conversation import Summary
    from app.memory import DeepSeekSummarizer

    payload = {
        "topico": "mercado",
        "periodo_em_foco": "outubro/2026",
        "fatos": [f"f{i}" for i in range(15)],
    }
    llm = FakeLLM(content=json.dumps(payload))
    s = DeepSeekSummarizer(api_key="k", client=llm)
    out = await s.summarize(Summary(topico="antes"), _turns(tmp_path))
    assert out.topico == "mercado" and out.periodo_em_foco == "outubro/2026"
    assert len(out.fatos) == 10
    assert llm.kwargs["response_format"] == {"type": "json_object"}
    assert llm.kwargs["temperature"] == 0
    user_msg = llm.kwargs["messages"][-1]["content"]
    assert "Tópico: antes" in user_msg
    assert "Usuário: quanto gastei no mercado em outubro?" in user_msg
    assert "Assistente: R$ 420,00" in user_msg


@pytest.mark.parametrize(
    "llm",
    [
        FakeLLM(content="isso não é json"),
        FakeLLM(content=json.dumps(["lista"])),
        FakeLLM(content=json.dumps({"fatos": "não é lista"})),
        FakeLLM(exc=RuntimeError("timeout")),
    ],
)
async def test_summarizer_erros(tmp_path, llm):
    from app.memory import DeepSeekSummarizer, SummarizerError

    with pytest.raises(SummarizerError):
        await DeepSeekSummarizer(api_key="k", client=llm).summarize(None, _turns(tmp_path))
