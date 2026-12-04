"""Testes unitários do store de sessões da tela de criação da planilha (T23 — subtarefa 1)."""

import sqlite3
import threading
from contextlib import closing

import pytest

from app.setup_session import SessionInfo, SetupSessionStore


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
    s = SetupSessionStore(str(tmp_path / "data" / "bot.db"), clock=clock)
    s.init()
    return s


def test_init_cria_diretorio_e_e_idempotente(tmp_path, clock):
    path = str(tmp_path / "a" / "b" / "bot.db")
    store = SetupSessionStore(path, clock=clock)
    store.init()
    store.init()
    assert store.db_path == path
    with closing(sqlite3.connect(path)) as conn:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert "setup_sessions" in tables


def test_colunas_da_tabela(store):
    with closing(sqlite3.connect(store.db_path)) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(setup_sessions)")}
    assert cols == {"token", "t_id", "created_at", "expires_at", "used_at"}


def test_create_gera_tokens_unicos_com_vencimento(store, clock):
    a = store.create(1)
    b = store.create(1)
    assert a != b
    assert len(a) >= 43
    assert store.peek(a) == SessionInfo(token=a, t_id=1, expires_at=clock.now + 1800)


def test_consume_e_de_uso_unico(store):
    token = store.create(7)
    assert store.consume(token).t_id == 7
    assert store.consume(token) is None
    assert store.peek(token) is None


def test_peek_nao_consome(store):
    token = store.create(7)
    assert store.peek(token) is not None
    assert store.peek(token) is not None
    assert store.consume(token) is not None


def test_peek_e_consume_ignoram_vencido(store, clock):
    token = store.create(3)
    clock.now += 1801
    assert store.peek(token) is None
    assert store.consume(token) is None


def test_purge_expired_remove_vencidos_e_usados(store, clock):
    usado = store.create(1)
    store.consume(usado)
    vivo = store.create(2)
    clock.now += 1801
    assert store.purge_expired() == 2
    assert store.peek(vivo) is None


def test_consume_concorrente_so_um_ganha(store):
    token = store.create(9)
    resultados = []
    barreira = threading.Barrier(4)

    def consumir():
        barreira.wait()
        resultados.append(store.consume(token))

    threads = [threading.Thread(target=consumir) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(1 for r in resultados if r is not None) == 1
