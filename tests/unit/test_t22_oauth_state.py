"""Testes unitários do store de states OAuth (T22 — subtarefa 1)."""

import sqlite3
import threading
from contextlib import closing

import pytest
from cryptography.fernet import Fernet

from app.crypto import TokenCipher
from app.oauth_state import OAuthStateStore, StateInfo

VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    cipher = TokenCipher([Fernet.generate_key().decode()])
    s = OAuthStateStore(str(tmp_path / "data" / "bot.db"), cipher, clock=clock)
    s.init()
    return s


def test_init_cria_diretorio_e_e_idempotente(tmp_path, clock):
    cipher = TokenCipher([Fernet.generate_key().decode()])
    path = str(tmp_path / "a" / "b" / "bot.db")
    store = OAuthStateStore(path, cipher, clock=clock)
    store.init()
    store.init()
    assert store.db_path == path
    with closing(sqlite3.connect(path)) as conn:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert "oauth_states" in tables


def test_create_gera_states_unicos(store):
    a = store.create(1, "v1")
    b = store.create(1, "v2")
    assert a != b
    assert len(a) >= 43


def test_colunas_da_tabela(store):
    with closing(sqlite3.connect(store.db_path)) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(oauth_states)")}
    assert cols == {"state", "t_id", "code_verifier", "created_at", "expires_at", "used_at"}


def test_verifier_nao_fica_em_texto_puro(store):
    store.create(1, VERIFIER)
    with closing(sqlite3.connect(store.db_path)) as conn:
        (blob,) = conn.execute("SELECT code_verifier FROM oauth_states").fetchone()
    assert isinstance(blob, bytes)
    assert VERIFIER.encode() not in blob
    with open(store.db_path, "rb") as f:
        assert VERIFIER.encode() not in f.read()


def test_consume_devolve_info_e_nao_vaza_verifier_no_repr(store, clock):
    s = store.create(7, VERIFIER)
    info = store.consume(s)
    assert isinstance(info, StateInfo)
    assert (info.state, info.t_id, info.code_verifier) == (s, 7, VERIFIER)
    assert info.expires_at == clock.now + 600
    assert VERIFIER not in repr(info)


def test_consume_uso_unico(store):
    s = store.create(7, VERIFIER)
    assert store.consume(s) is not None
    assert store.consume(s) is None
    assert store.peek(s) is None


def test_state_vencido(store, clock):
    s = store.create(7, VERIFIER)
    clock.now += 601
    assert store.peek(s) is None
    assert store.consume(s) is None


def test_state_inexistente(store):
    assert store.peek("nao-existe") is None
    assert store.consume("nao-existe") is None


def test_peek_nao_consome(store):
    s = store.create(7, VERIFIER)
    assert store.peek(s).t_id == 7
    assert store.consume(s).t_id == 7


def test_consume_concorrente_so_um_vence(store):
    s = store.create(7, VERIFIER)
    resultados = []
    barreira = threading.Barrier(20)

    def tentar():
        barreira.wait()
        resultados.append(store.consume(s))

    threads = [threading.Thread(target=tentar) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r is not None for r in resultados) == 1


def test_purge_expired_apaga_vencidos_e_usados(store, clock):
    vencido = store.create(1, "a")
    clock.now += 601
    usado = store.create(2, "b")
    store.consume(usado)
    valido = store.create(3, "c")
    assert store.purge_expired() == 2
    assert store.peek(valido).t_id == 3
    assert store.peek(vencido) is None
    assert store.consume(usado) is None


def test_ttl_customizado(store, clock):
    cipher = store.cipher
    outro = OAuthStateStore(store.db_path, cipher, clock=clock, ttl_seconds=30)
    s = outro.create(1, VERIFIER)
    assert outro.peek(s).expires_at == clock.now + 30
    clock.now += 31
    assert outro.peek(s) is None
