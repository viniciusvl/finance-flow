"""Testes unitários do contexto da T31 (subtarefa 1: orçamento e reset)."""

import pytest

from app.conversation import ConversationStore, Summary
from app.memory import Context, ConversationMemory

CHAT = 111


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        self.now += 1
        return self.now


class NoopSummarizer:
    """Resumidor que não é chamado pelos testes de contexto."""

    async def summarize(self, previous, turns):
        raise AssertionError("não deveria resumir")


@pytest.fixture
def store(tmp_path):
    s = ConversationStore(
        str(tmp_path / "bot.db"), clock=Clock(), ttl_seconds=10**9, max_chars=10_000
    )
    s.init()
    return s


def memory(store, **kw):
    params = dict(keep_recent=2, compact_after=100, max_context_chars=10_000)
    params.update(kw)
    return ConversationMemory(store, NoopSummarizer(), **params)


def test_contexto_vazio(store):
    ctx = memory(store).context(CHAT)
    assert ctx == Context(summary=None, recent=())
    assert ctx.is_empty()
    assert ctx.as_messages() == []


def test_contexto_com_resumo_e_turnos(store):
    t = store.add(CHAT, "user", "oi")
    store.compact(CHAT, Summary(topico="gastos"), upto_id=t.id)
    store.add(CHAT, "user", "quanto gastei?")
    store.add(CHAT, "assistant", "R$ 10,00")

    ctx = memory(store).context(CHAT)
    assert not ctx.is_empty()
    assert ctx.summary.topico == "gastos"
    assert [turn.text for turn in ctx.recent] == ["quanto gastei?", "R$ 10,00"]
    assert ctx.as_messages() == [
        {"role": "system", "content": "Resumo da conversa até aqui:\nTópico: gastos"},
        {"role": "user", "content": "quanto gastei?"},
        {"role": "assistant", "content": "R$ 10,00"},
    ]


def test_resumo_vazio_nao_vira_mensagem_system(store):
    t = store.add(CHAT, "user", "oi")
    store.compact(CHAT, Summary(), upto_id=t.id)
    store.add(CHAT, "user", "tudo bem?")
    ctx = memory(store).context(CHAT)
    assert ctx.as_messages() == [{"role": "user", "content": "tudo bem?"}]


def test_orcamento_corta_os_mais_antigos(store):
    for texto in ["a" * 10, "b" * 10, "c" * 10, "d" * 10]:
        store.add(CHAT, "user", texto)
    ctx = memory(store, max_context_chars=25).context(CHAT)
    assert [turn.text[0] for turn in ctx.recent] == ["c", "d"]


def test_orcamento_inclui_o_resumo(store):
    t = store.add(CHAT, "user", "x")
    store.compact(CHAT, Summary(topico="abc"), upto_id=t.id)  # "Tópico: abc" = 11 chars
    for texto in ["a" * 10, "b" * 10]:
        store.add(CHAT, "user", texto)
    ctx = memory(store, max_context_chars=25).context(CHAT)
    total = len(ctx.summary.to_text()) + sum(len(turn.text) for turn in ctx.recent)
    assert total <= 25
    assert [turn.text[0] for turn in ctx.recent] == ["b"]


def test_ultimo_turno_sempre_fica(store):
    store.add(CHAT, "user", "uma mensagem bem maior que o orçamento")
    ctx = memory(store, max_context_chars=5).context(CHAT)
    assert [turn.text for turn in ctx.recent] == ["uma mensagem bem maior que o orçamento"]


def test_reset_delega_ao_store(store):
    store.add(CHAT, "user", "oi")
    mem = memory(store)
    assert mem.reset(CHAT) is True
    assert mem.context(CHAT).is_empty()
    assert mem.reset(CHAT) is False
