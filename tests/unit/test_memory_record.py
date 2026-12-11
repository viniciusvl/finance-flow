"""Testes unitários da compactação incremental da T31 (subtarefa 2: `record`)."""

import pytest

from app.conversation import ConversationStore, Summary
from app.memory import ConversationMemory, SummarizerError

CHAT = 111


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        self.now += 1
        return self.now


class FakeSummarizer:
    """Resumidor que acumula os fatos dos turnos resumidos."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[Summary | None, list[str]]] = []
        self.fail = fail

    async def summarize(self, previous, turns):
        self.calls.append((previous, [turn.text for turn in turns]))
        if self.fail:
            raise SummarizerError("llm fora")
        anteriores = previous.fatos if previous else ()
        return Summary(topico="gastos", fatos=anteriores + tuple(t.text for t in turns))


@pytest.fixture
def store(tmp_path):
    s = ConversationStore(
        str(tmp_path / "bot.db"), clock=Clock(), ttl_seconds=10**9, max_chars=10_000
    )
    s.init()
    return s


def memory(store, summarizer=None, **kw):
    params = dict(keep_recent=2, compact_after=4, hard_limit=6, max_context_chars=10_000)
    params.update(kw)
    return ConversationMemory(store, summarizer or FakeSummarizer(), **params)


async def falar(mem, n, start=1):
    for i in range(start, start + n):
        await mem.record(CHAT, "user" if i % 2 else "assistant", f"m{i}")


async def test_nao_compacta_no_limite(store):
    summ = FakeSummarizer()
    await falar(memory(store, summ), 4)
    assert summ.calls == []
    assert [turn.text for turn in store.turns(CHAT)] == ["m1", "m2", "m3", "m4"]


async def test_compacta_uma_vez_ao_passar_do_limite(store):
    summ = FakeSummarizer()
    await falar(memory(store, summ), 5)
    assert summ.calls == [(None, ["m1", "m2", "m3"])]
    assert [turn.text for turn in store.turns(CHAT)] == ["m4", "m5"]
    assert store.summary(CHAT).fatos == ("m1", "m2", "m3")


async def test_resumo_rolante(store):
    summ = FakeSummarizer()
    await falar(memory(store, summ), 8)
    previous, textos = summ.calls[1]
    assert previous.fatos == ("m1", "m2", "m3")
    assert textos == ["m4", "m5", "m6"]
    assert store.summary(CHAT).fatos == ("m1", "m2", "m3", "m4", "m5", "m6")


async def test_falha_mantem_turnos_e_resumo_anterior(store):
    summ = FakeSummarizer(fail=True)
    await falar(memory(store, summ), 6)
    assert [turn.text for turn in store.turns(CHAT)] == [f"m{i}" for i in range(1, 7)]
    assert store.summary(CHAT) is None


async def test_teto_rigido_descarta_os_mais_antigos(store):
    await falar(memory(store, FakeSummarizer(fail=True)), 9)
    assert [turn.text for turn in store.turns(CHAT)] == [f"m{i}" for i in range(4, 10)]


async def test_teto_rigido_preserva_o_resumo(store):
    summ = FakeSummarizer()
    mem = memory(store, summ)
    await falar(mem, 5)  # compacta m1..m3
    summ.fail = True
    await falar(mem, 5, start=6)  # m6..m10, falha no resumo e aplica o teto
    assert store.summary(CHAT).fatos == ("m1", "m2", "m3")
    assert [turn.text for turn in store.turns(CHAT)] == [f"m{i}" for i in range(5, 11)]


async def test_falha_nao_loga_texto_da_conversa(store, caplog):
    await falar(memory(store, FakeSummarizer(fail=True)), 5)
    assert "compactação adiada" in caplog.text
    assert "m1" not in caplog.text


async def test_falha_nao_loga_texto_sentinela_unico(store, caplog):
    sentinela = "SENTINELA-7f3c9a"
    mem = memory(store, FakeSummarizer(fail=True))
    for i in range(5):
        await mem.record(CHAT, "user", f"{sentinela}-{i}")
    assert "compactação adiada" in caplog.text
    assert sentinela not in caplog.text
