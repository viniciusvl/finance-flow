"""Testes unitários dos tipos e do armazenamento da T30."""

import sqlite3

import pytest

from app.conversation import ConversationStore, Summary

CHAT = 111
OTHER = 222


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store(tmp_path):
    clock = Clock()
    s = ConversationStore(str(tmp_path / "bot.db"), clock=clock, ttl_seconds=3600, max_chars=20)
    s.init()
    s.init()  # idempotente
    s.clock_ref = clock
    return s


def test_summary_vazio():
    vazio = Summary()
    assert vazio.is_empty()
    assert vazio.to_text() == ""


def test_summary_to_text_com_todos_os_campos():
    resumo = Summary(
        topico="mercado",
        periodo_em_foco="outubro/2026",
        filtros="crédito",
        pagamento_em_edicao="padaria",
        preferencias="sem centavos",
        fatos=("mercado = Assaí",),
    )
    assert resumo.to_text() == (
        "Tópico: mercado\n"
        "Período em foco: outubro/2026\n"
        "Filtros: crédito\n"
        "Pagamento em edição: padaria\n"
        "Preferências: sem centavos\n"
        "Fatos:\n"
        "- mercado = Assaí"
    )
    assert not resumo.is_empty()


def test_summary_roundtrip_ignora_chaves_desconhecidas():
    resumo = Summary(topico="x", fatos=("a", "b"))
    assert Summary.from_dict({**resumo.to_dict(), "extra": 1}) == resumo


def test_add_grava_turno_e_devolve_dados(store):
    turno = store.add(CHAT, "user", "oi")
    assert turno.chat_id == CHAT
    assert turno.role == "user"
    assert turno.text == "oi"
    assert turno.created_at == 1_000_000.0
    assert store.turns(CHAT) == [turno]


@pytest.mark.parametrize("role,text", [("system", "x"), ("user", ""), ("user", "  ")])
def test_add_invalido(store, role, text):
    with pytest.raises(ValueError):
        store.add(CHAT, role, text)


def test_add_corta_texto_longo(store):
    turno = store.add(CHAT, "user", "a" * 100)
    assert len(turno.text) == 20
    assert turno.text == "a" * 19 + "…"


def test_turns_ordenados_e_chats_isolados(store):
    primeiro = store.add(CHAT, "user", "um")
    segundo = store.add(CHAT, "assistant", "dois")
    store.add(OTHER, "user", "outro")
    assert [t.id for t in store.turns(CHAT)] == [primeiro.id, segundo.id]
    assert [t.text for t in store.turns(OTHER)] == ["outro"]


def test_reset(store):
    assert store.reset(CHAT) is False
    store.add(CHAT, "user", "oi")
    assert store.reset(CHAT) is True
    assert store.turns(CHAT) == []
    assert store.reset(CHAT) is False


def test_reset_apaga_resumo(store):
    store.add(CHAT, "user", "oi")
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO conversation_summaries (chat_id, data, updated_at) VALUES (?, ?, ?)",
            (CHAT, "{}", 1_000_000.0),
        )
    assert store.reset(CHAT) is True
    with sqlite3.connect(store.db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM conversation_summaries WHERE chat_id = ?", (CHAT,)
        ).fetchone()
    assert row is None


def test_persiste_entre_instancias(tmp_path):
    clock = Clock()
    db = str(tmp_path / "bot.db")
    a = ConversationStore(db, clock=clock)
    a.init()
    a.add(CHAT, "user", "persistiu")
    b = ConversationStore(db, clock=clock)
    b.init()
    assert [t.text for t in b.turns(CHAT)] == ["persistiu"]
