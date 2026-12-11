"""Casos de borda do ConnectService (T26) além do aceite."""

from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from app.connect import ConnectService
from app.crypto import TokenCipher
from app.oauth_state import OAuthStateStore
from app.sheet_creator import sheet_url
from app.users import UserRepository

pytestmark = pytest.mark.task("T26")

BASE = "https://agents.example.com/finance-flow"


class FakeSheets:
    def __init__(self) -> None:
        self.forgotten: list[int] = []

    def forget(self, t_id: int) -> None:
        self.forgotten.append(t_id)


@pytest.fixture
def parts(tmp_path):
    cipher = TokenCipher([Fernet.generate_key().decode()])
    db = str(tmp_path / "bot.db")
    states = OAuthStateStore(db, cipher)
    states.init()
    users = UserRepository(db, cipher)
    users.init()
    sheets = FakeSheets()
    return ConnectService(states, users, sheets, BASE), states, users, sheets


async def test_link_reaproveita_base_url_e_gera_state_novo(parts):
    service, states, _, _ = parts
    url_a = await service.link(1)
    url_b = await service.link(2)
    assert url_a != url_b
    token_a = parse_qs(urlparse(url_a).query)["t"][0]
    token_b = parse_qs(urlparse(url_b).query)["t"][0]
    assert states.peek(token_a).t_id == 1
    assert states.peek(token_b).t_id == 2


def test_disconnect_com_so_planilha_devolve_true(parts):
    service, _, users, sheets = parts
    users.upsert_user(1)
    users.set_sheet(1, "S1")
    assert service.disconnect(1) is True
    assert 1 in sheets.forgotten


def test_disconnect_sem_nada_devolve_false(parts):
    service, _, _, sheets = parts
    assert service.disconnect(42) is False
    assert sheets.forgotten == [42]


def test_sheet_link_sem_planilha(parts):
    service, _, users, _ = parts
    users.upsert_user(1)
    assert service.sheet_link(1) is None


def test_sheet_link_com_planilha(parts):
    service, _, users, _ = parts
    users.upsert_user(1)
    users.set_sheet(1, "S1")
    assert service.sheet_link(1) == sheet_url("S1")
