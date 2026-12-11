"""Casos de borda do UserSheets (T25) além do aceite: APIError 403/404 e cache."""

import gspread
import pytest
from cryptography.fernet import Fernet

from app.crypto import TokenCipher
from app.sheet_schema import SheetSchema
from app.user_sheets import SheetMissing, UserSheets
from app.users import UserRepository

pytestmark = pytest.mark.task("T25")

SCHEMA = SheetSchema.load("config/planilha.yaml")


class FakeResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.text = "erro"
        self.content = b"erro"
        self.headers = {}

    def json(self):
        return {"error": {"code": self.status_code, "message": "erro"}}


class FakeCredentials:
    async def access_token(self, t_id: int) -> str:
        return "tok-1"


class FakeWorksheet:
    def get_all_values(self, **_kw):
        return []


class FakeClient:
    def __init__(self, erro: Exception) -> None:
        self.erro = erro

    def open_by_key(self, sheet_id):
        raise self.erro


@pytest.fixture
def build(tmp_path):
    repo = UserRepository(str(tmp_path / "bot.db"), TokenCipher([Fernet.generate_key().decode()]))
    repo.init()
    repo.upsert_user(1)
    repo.set_sheet(1, "S1")

    def _build(erro: Exception) -> UserSheets:
        return UserSheets(
            FakeCredentials(), repo, SCHEMA, client_factory=lambda _token: FakeClient(erro)
        )

    return _build


async def test_api_error_403_vira_sheet_missing(build):
    us = build(gspread.exceptions.APIError(FakeResponse(403)))
    with pytest.raises(SheetMissing):
        await us.writer(1)


async def test_api_error_404_vira_sheet_missing(build):
    us = build(gspread.exceptions.APIError(FakeResponse(404)))
    with pytest.raises(SheetMissing):
        await us.gastos(1)


async def test_api_error_500_propaga(build):
    us = build(gspread.exceptions.APIError(FakeResponse(500)))
    with pytest.raises(gspread.exceptions.APIError):
        await us.writer(1)


async def test_erro_nao_deixa_cache_envenenado(build):
    us = build(gspread.exceptions.WorksheetNotFound(SCHEMA.aba))
    with pytest.raises(SheetMissing):
        await us.writer(1)
    assert us._cache == {}
