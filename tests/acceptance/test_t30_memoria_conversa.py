"""Aceite da T30: memória curta de conversa. Spec: specs/tasks/T30-memoria-conversa.md"""

import pytest

pytestmark = pytest.mark.task("T30")

CHAT = 111
OTHER = 222


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def store(tmp_path):
    from app.conversation import ConversationStore

    clock = Clock()
    s = ConversationStore(str(tmp_path / "bot.db"), clock=clock, ttl_seconds=3600, max_chars=50)
    s.init()
    s.init()  # idempotente
    s.clock_ref = clock
    return s


def test_add_e_turns_em_ordem(store):
    a = store.add(CHAT, "user", "quanto gastei hoje?")
    b = store.add(CHAT, "assistant", "R$ 10,00")
    turns = store.turns(CHAT)
    assert [t.id for t in turns] == [a.id, b.id]
    assert [(t.role, t.text) for t in turns] == [
        ("user", "quanto gastei hoje?"),
        ("assistant", "R$ 10,00"),
    ]
    assert turns[0].chat_id == CHAT and turns[0].created_at == 1_000_000.0


@pytest.mark.parametrize("role,text", [("system", "x"), ("user", ""), ("user", "   ")])
def test_add_invalido(store, role, text):
    with pytest.raises(ValueError):
        store.add(CHAT, role, text)


def test_texto_longo_e_cortado(store):
    turn = store.add(CHAT, "user", "a" * 200)
    assert len(turn.text) == 50 and turn.text.endswith("…")
    assert store.turns(CHAT)[0].text == turn.text


def test_chats_isolados(store):
    store.add(CHAT, "user", "meu")
    store.add(OTHER, "user", "do outro")
    assert [t.text for t in store.turns(CHAT)] == ["meu"]
    assert [t.text for t in store.turns(OTHER)] == ["do outro"]


def test_summary_texto_e_roundtrip():
    from app.conversation import Summary

    vazio = Summary()
    assert vazio.is_empty() and vazio.to_text() == ""
    s = Summary(
        topico="gastos com mercado",
        periodo_em_foco="outubro/2026",
        filtros="cartão de crédito",
        fatos=("prefere valores sem centavos", "mercado = Assaí"),
    )
    texto = s.to_text()
    assert "Tópico: gastos com mercado" in texto
    assert "Período em foco: outubro/2026" in texto
    assert "Filtros: cartão de crédito" in texto
    assert "Pagamento em edição" not in texto
    assert "Fatos:" in texto and "- mercado = Assaí" in texto
    assert Summary.from_dict({**s.to_dict(), "extra": 1}) == s


def test_compact_grava_resumo_e_apaga_turnos(store):
    from app.conversation import Summary

    t1 = store.add(CHAT, "user", "um")
    t2 = store.add(CHAT, "assistant", "dois")
    t3 = store.add(CHAT, "user", "três")
    store.add(OTHER, "user", "outro chat")
    resumo = Summary(topico="teste")
    store.compact(CHAT, resumo, upto_id=t2.id)
    assert [t.id for t in store.turns(CHAT)] == [t3.id]
    assert store.summary(CHAT) == resumo
    assert len(store.turns(OTHER)) == 1
    store.compact(CHAT, Summary(topico="novo"), upto_id=t1.id)
    assert store.summary(CHAT).topico == "novo"


def test_reset(store):
    from app.conversation import Summary

    assert store.reset(CHAT) is False
    t = store.add(CHAT, "user", "oi")
    store.compact(CHAT, Summary(topico="x"), upto_id=t.id - 1)
    assert store.reset(CHAT) is True
    assert store.turns(CHAT) == [] and store.summary(CHAT) is None


def test_expira_por_inatividade(store):
    from app.conversation import Summary

    t = store.add(CHAT, "user", "antigo")
    store.compact(CHAT, Summary(topico="velho"), upto_id=t.id - 1)
    assert store.last_activity(CHAT) == 1_000_000.0
    store.clock_ref.now += 3600  # exatamente no limite: ainda vale
    assert len(store.turns(CHAT)) == 1
    store.clock_ref.now += 1
    assert store.turns(CHAT) == []
    assert store.summary(CHAT) is None
    assert store.last_activity(CHAT) is None


def test_add_depois_de_expirar_comeca_do_zero(store):
    store.add(CHAT, "user", "antigo")
    store.clock_ref.now += 4000
    store.add(CHAT, "user", "novo")
    assert [t.text for t in store.turns(CHAT)] == ["novo"]


def test_atividade_renova_o_prazo(store):
    store.add(CHAT, "user", "um")
    store.clock_ref.now += 3000
    store.add(CHAT, "assistant", "dois")
    store.clock_ref.now += 3000
    assert len(store.turns(CHAT)) == 2


def test_purge_expired(store):
    store.add(CHAT, "user", "a")
    store.add(OTHER, "user", "b")
    store.clock_ref.now += 2000
    store.add(OTHER, "user", "c")
    store.clock_ref.now += 2000
    assert store.purge_expired() == 1
    assert store.turns(CHAT) == []
    assert len(store.turns(OTHER)) == 2


def test_persiste_entre_instancias(tmp_path):
    from app.conversation import ConversationStore

    clock = Clock()
    db = str(tmp_path / "bot.db")
    a = ConversationStore(db, clock=clock)
    a.init()
    a.add(CHAT, "user", "persistiu")
    b = ConversationStore(db, clock=clock)
    b.init()
    assert [t.text for t in b.turns(CHAT)] == ["persistiu"]
