from datetime import date, datetime
from zoneinfo import ZoneInfo

import gspread
import pytest
from cryptography.fernet import Fernet

from app.crypto import TokenCipher
from app.google_credentials import ReconnectRequired
from app.queries import GastosRepository
from app.sheet_schema import SheetSchema
from app.sheets import PagamentoSheetWriter
from app.user_sheets import SheetMissing, SheetNotCreated, UserSheets
from app.users import UserRepository
from tests.acceptance.test_t16_bot_flow_v2 import pagamento

pytestmark = pytest.mark.task("T25")

SCHEMA = SheetSchema.load("config/planilha.yaml")
AGORA = datetime(2026, 10, 9, 15, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))


class FakeWorksheet:
    def __init__(self):
        self.rows = []

    def row_values(self, i):
        return list(self.rows[i - 1]) if len(self.rows) >= i else []

    def insert_row(self, values, index=1):
        self.rows.insert(index - 1, list(values))

    def col_values(self, col):
        return [r[col - 1] if len(r) >= col else "" for r in self.rows]

    def append_row(self, values, value_input_option=None):
        self.rows.append(list(values))

    def get_all_values(self, **_kw):
        return [list(r) for r in self.rows]


class FakeSpreadsheet:
    def __init__(self, abas):
        self.abas = abas

    def worksheet(self, nome):
        if nome not in self.abas:
            raise gspread.exceptions.WorksheetNotFound(nome)
        return self.abas[nome]


class FakeGoogle:
    """Simula as planilhas de vários usuários; registra os tokens usados."""

    def __init__(self):
        self.planilhas = {}
        self.tokens = []

    def nova(self, sheet_id, aba=SCHEMA.aba):
        ws = FakeWorksheet()
        self.planilhas[sheet_id] = FakeSpreadsheet({aba: ws})
        return ws

    def factory(self, token):
        self.tokens.append(token)
        google = self

        class Client:
            def open_by_key(self, sheet_id):
                if sheet_id not in google.planilhas:
                    raise gspread.exceptions.SpreadsheetNotFound(sheet_id)
                return google.planilhas[sheet_id]

        return Client()


class FakeCredentials:
    def __init__(self):
        self.tokens = {1: "tok-1", 2: "tok-2"}
        self.exc = None

    async def access_token(self, t_id):
        if self.exc:
            raise self.exc
        return self.tokens[t_id]


@pytest.fixture
def ctx(tmp_path):
    repo = UserRepository(str(tmp_path / "bot.db"), TokenCipher([Fernet.generate_key().decode()]))
    repo.init()
    for t_id, sheet in [(1, "S1"), (2, "S2")]:
        repo.upsert_user(t_id)
        repo.set_sheet(t_id, sheet)
    google = FakeGoogle()
    google.nova("S1")
    google.nova("S2")
    creds = FakeCredentials()
    return UserSheets(creds, repo, SCHEMA, client_factory=google.factory), repo, google, creds


async def test_writer_grava_na_planilha_do_usuario(ctx):
    us, _, google, _ = ctx
    w = await us.writer(1)
    assert isinstance(w, PagamentoSheetWriter)
    assert w.append_pagamento(pagamento(), "Maria", AGORA, "id-1") is True
    ws1 = google.planilhas["S1"].abas[SCHEMA.aba]
    assert ws1.rows[0] == SCHEMA.header()
    assert ws1.rows[1][-1] == "id-1"
    assert google.planilhas["S2"].abas[SCHEMA.aba].rows == []
    assert google.tokens == ["tok-1"]


async def test_gastos_le_a_planilha_do_usuario(ctx):
    us, _, _, _ = ctx
    (await us.writer(2)).append_pagamento(pagamento(), "João", AGORA, "id-9")
    g = await us.gastos(2)
    assert isinstance(g, GastosRepository)
    (reg,) = g.registros()
    assert reg.data == date(2026, 10, 9)
    assert (await us.gastos(1)).registros() == []


async def test_reaproveita_objetos_com_mesmo_token(ctx):
    us, _, google, _ = ctx
    assert await us.writer(1) is await us.writer(1)
    assert await us.gastos(1) is await us.gastos(1)
    assert google.tokens == ["tok-1"]


async def test_token_novo_recria_cliente(ctx):
    us, _, google, creds = ctx
    w1 = await us.writer(1)
    creds.tokens[1] = "tok-1b"
    w2 = await us.writer(1)
    assert w2 is not w1
    assert google.tokens == ["tok-1", "tok-1b"]


async def test_sem_planilha(ctx):
    us, repo, _, _ = ctx
    repo.upsert_user(3)
    with pytest.raises(SheetNotCreated):
        await us.writer(3)
    with pytest.raises(SheetNotCreated):
        await us.gastos(3)


async def test_reconexao_propaga(ctx):
    us, _, _, creds = ctx
    creds.exc = ReconnectRequired()
    with pytest.raises(ReconnectRequired):
        await us.writer(1)


async def test_planilha_apagada(ctx):
    us, _, google, _ = ctx
    del google.planilhas["S1"]
    with pytest.raises(SheetMissing):
        await us.writer(1)


async def test_aba_ausente(ctx):
    us, _, google, _ = ctx
    google.planilhas["S1"] = FakeSpreadsheet({"Outra": FakeWorksheet()})
    with pytest.raises(SheetMissing):
        await us.gastos(1)


async def test_forget_descarta_cache(ctx):
    us, _, google, _ = ctx
    w1 = await us.writer(1)
    us.forget(1)
    assert await us.writer(1) is not w1
    assert google.tokens == ["tok-1", "tok-1"]
