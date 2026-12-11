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


def test_summary_inicial_e_none(store):
    assert store.summary(CHAT) is None


def test_compact_grava_resumo_substitui_e_apaga_turnos(store):
    t1 = store.add(CHAT, "user", "um")
    t2 = store.add(CHAT, "assistant", "dois")
    t3 = store.add(CHAT, "user", "três")
    resumo = Summary(topico="mercado", fatos=("mercado = Assaí",))
    store.compact(CHAT, resumo, upto_id=t2.id)
    assert store.summary(CHAT) == resumo
    assert [t.id for t in store.turns(CHAT)] == [t3.id]
    store.compact(CHAT, Summary(topico="novo"), upto_id=t1.id)
    assert store.summary(CHAT) == Summary(topico="novo")
    assert [t.id for t in store.turns(CHAT)] == [t3.id]


def test_compact_nao_afeta_outro_chat(store):
    store.add(CHAT, "user", "um")
    outro = store.add(OTHER, "user", "do outro")
    store.compact(CHAT, Summary(topico="x"), upto_id=outro.id)
    assert [t.id for t in store.turns(OTHER)] == [outro.id]
    assert store.summary(OTHER) is None


def test_last_activity_considera_resumo(store):
    turno = store.add(CHAT, "user", "oi")
    store.clock_ref.now += 100
    store.compact(CHAT, Summary(topico="x"), upto_id=turno.id - 1)
    assert store.last_activity(CHAT) == 1_000_100.0


def test_last_activity_none_quando_vazio(store):
    assert store.last_activity(CHAT) is None
    store.add(CHAT, "user", "oi")
    assert store.last_activity(CHAT) == 1_000_000.0


def test_expira_no_limite_e_renova_com_atividade(store):
    store.add(CHAT, "user", "um")
    store.clock_ref.now += 3600  # exatamente no limite: continua válido
    assert len(store.turns(CHAT)) == 1
    store.add(CHAT, "assistant", "dois")  # nova atividade renova o prazo
    store.clock_ref.now += 3600
    assert len(store.turns(CHAT)) == 2
    store.clock_ref.now += 1
    assert store.turns(CHAT) == []


def test_expira_apaga_resumo_e_last_activity(store):
    turno = store.add(CHAT, "user", "antigo")
    store.compact(CHAT, Summary(topico="velho"), upto_id=turno.id - 1)
    store.clock_ref.now += 3601
    assert store.summary(CHAT) is None
    assert store.last_activity(CHAT) is None
    assert store.turns(CHAT) == []


def test_add_depois_de_expirar_comeca_do_zero(store):
    store.add(CHAT, "user", "antigo")
    store.clock_ref.now += 4000
    novo = store.add(CHAT, "user", "novo")
    assert [t.id for t in store.turns(CHAT)] == [novo.id]
    assert store.turns(CHAT)[0].text == "novo"


def test_purge_expired_apaga_so_inativos(store):
    store.add(CHAT, "user", "a")
    store.add(OTHER, "user", "b")
    store.clock_ref.now += 2000
    store.add(OTHER, "user", "c")
    store.clock_ref.now += 2000
    assert store.purge_expired() == 1
    assert store.turns(CHAT) == []
    assert [t.text for t in store.turns(OTHER)] == ["b", "c"]
    assert store.purge_expired() == 0


def test_purge_expired_considera_chat_so_com_resumo(store):
    turno = store.add(CHAT, "user", "a")
    store.compact(CHAT, Summary(topico="a"), upto_id=turno.id)
    store.clock_ref.now += 4000
    assert store.purge_expired() == 1
    assert store.summary(CHAT) is None


def test_persiste_entre_instancias(tmp_path):
    clock = Clock()
    db = str(tmp_path / "bot.db")
    a = ConversationStore(db, clock=clock)
    a.init()
    a.add(CHAT, "user", "persistiu")
    b = ConversationStore(db, clock=clock)
    b.init()
    assert [t.text for t in b.turns(CHAT)] == ["persistiu"]
