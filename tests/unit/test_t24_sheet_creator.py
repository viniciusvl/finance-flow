"""Casos de borda do SheetCreator (T24) além do aceite: 429, 401 na formatação,
lock por usuário e resposta sem planilha."""

import asyncio

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app.crypto import TokenCipher
from app.google_credentials import ReconnectRequired
from app.sheet_creator import SHEETS_API, TITULO_PADRAO, SheetCreator
from app.sheet_schema import SheetSchema
from app.sheets import SheetsError
from app.users import UserRepository

pytestmark = pytest.mark.task("T24")

SCHEMA = SheetSchema.load("config/planilha.yaml")
TOKEN = "ya29.token-secreto"
CRIADA = {"spreadsheetId": "NEW1", "sheets": [{"properties": {"sheetId": 77}}]}
BATCH = f"{SHEETS_API}/NEW1:batchUpdate"


class FakeCredentials:
    async def access_token(self, t_id: int) -> str:
        return TOKEN


async def no_sleep(_s: float) -> None:
    return None


@pytest.fixture
def repo(tmp_path):
    r = UserRepository(str(tmp_path / "bot.db"), TokenCipher([Fernet.generate_key().decode()]))
    r.init()
    r.upsert_user(1)
    r.upsert_user(2)
    return r


def criador(repo: UserRepository) -> SheetCreator:
    return SheetCreator(
        FakeCredentials(),
        repo,
        SCHEMA,
        "America/Sao_Paulo",
        http=httpx.AsyncClient(),
        sleep=no_sleep,
    )


@respx.mock
async def test_429_na_criacao_e_retentado(repo):
    create = respx.post(SHEETS_API).mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json=CRIADA)]
    )
    respx.post(BATCH).mock(return_value=httpx.Response(200, json={}))
    assert await criador(repo).ensure_sheet(1) == ("NEW1", True)
    assert create.call_count == 2


@respx.mock
async def test_401_na_formatacao_pede_reconexao_e_mantem_planilha(repo):
    respx.post(SHEETS_API).mock(return_value=httpx.Response(200, json=CRIADA))
    respx.post(BATCH).mock(return_value=httpx.Response(401))
    with pytest.raises(ReconnectRequired):
        await criador(repo).ensure_sheet(1)
    assert repo.get_sheet(1) == "NEW1"


@respx.mock
async def test_resposta_sem_planilha_vira_sheets_error(repo):
    respx.post(SHEETS_API).mock(return_value=httpx.Response(200, json={"sheets": []}))
    with pytest.raises(SheetsError):
        await criador(repo).ensure_sheet(1)
    assert repo.get_sheet(1) is None


@respx.mock
async def test_usuarios_diferentes_criam_planilhas_independentes(repo):
    respostas = [
        httpx.Response(
            200, json={"spreadsheetId": "S1", "sheets": [{"properties": {"sheetId": 1}}]}
        ),
        httpx.Response(
            200, json={"spreadsheetId": "S2", "sheets": [{"properties": {"sheetId": 2}}]}
        ),
    ]
    create = respx.post(SHEETS_API).mock(side_effect=respostas)
    respx.post(url__regex=rf"{SHEETS_API}/S\d:batchUpdate").mock(
        return_value=httpx.Response(200, json={})
    )
    c = criador(repo)
    resultados = await asyncio.gather(c.ensure_sheet(1), c.ensure_sheet(2))
    assert resultados == [("S1", True), ("S2", True)]
    assert create.call_count == 2


def test_titulo_personalizado_customiza_corpo(repo):
    from app.sheet_creator import build_create_body

    c = SheetCreator(
        FakeCredentials(),
        repo,
        SCHEMA,
        "America/Sao_Paulo",
        titulo="Meus gastos",
    )
    assert c.titulo == "Meus gastos"
    assert build_create_body(SCHEMA, c.titulo, c.timezone)["properties"]["title"] == "Meus gastos"
    assert TITULO_PADRAO == "Controle de gastos"
