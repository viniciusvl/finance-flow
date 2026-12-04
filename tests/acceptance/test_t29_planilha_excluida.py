from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import gspread
import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app.crypto import TokenCipher
from app.google_credentials import ReconnectRequired
from app.messages import (
    MSG_CALLBACK_PLANILHA_CRIADA,
    MSG_PLANILHA_EXCLUIDA,
    MSG_PLANILHA_FALHA_CRIAR,
    MSG_PLANILHA_NAO_RECRIADA,
    MSG_PLANILHA_RECRIADA,
    MSG_RECONECTAR,
)
from app.queries import ReadError
from app.sheet_creator import SHEETS_API, SheetCreator, sheet_url
from app.sheet_recovery import (
    CALLBACK_MANTER,
    CALLBACK_RECRIAR,
    SheetRecovery,
    handles,
    planilha_excluida_keyboard,
)
from app.sheet_schema import SheetSchema
from app.sheets import SheetsError
from app.user_sheets import SheetMissing, UserSheets, is_sheet_missing_error
from app.users import UserRepository
from tests.acceptance.test_t16_bot_flow_v2 import pagamento
from tests.acceptance.test_t25_planilha_por_usuario import FakeCredentials, FakeGoogle

pytestmark = pytest.mark.task("T29")

SCHEMA = SheetSchema.load("config/planilha.yaml")
AGORA = datetime(2026, 10, 9, 15, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))


def api_error(status):
    resposta = SimpleNamespace(
        status_code=status,
        text="erro",
        json=lambda: {"error": {"code": status, "message": "x", "status": "X"}},
    )
    return gspread.exceptions.APIError(resposta)


@pytest.fixture
def repo(tmp_path):
    r = UserRepository(str(tmp_path / "bot.db"), TokenCipher([Fernet.generate_key().decode()]))
    r.init()
    for t_id, sheet in [(1, "S1"), (2, "S2")]:
        r.upsert_user(t_id)
        r.set_sheet(t_id, sheet)
    return r


# ---------- delete_sheet ----------


def test_delete_sheet(repo):
    assert repo.delete_sheet(1) is True
    assert repo.get_sheet(1) is None
    assert repo.delete_sheet(1) is False
    assert repo.get_user(1) is not None
    assert repo.get_sheet(2) == "S2"


# ---------- detecção ----------


@pytest.mark.parametrize(
    "erro",
    [
        gspread.exceptions.SpreadsheetNotFound("x"),
        gspread.exceptions.WorksheetNotFound("x"),
        api_error(404),
        api_error(403),
    ],
)
def test_detecta_planilha_ausente(erro):
    assert is_sheet_missing_error(erro) is True
    try:
        try:
            raise erro
        except Exception as exc:
            raise SheetsError("falha ao gravar") from exc
    except SheetsError as embrulhado:
        assert is_sheet_missing_error(embrulhado) is True
    try:
        try:
            raise erro
        except Exception:
            raise ReadError("falha ao ler")  # noqa: B904 — cadeia implícita (__context__)
    except ReadError as implicito:
        assert is_sheet_missing_error(implicito) is True


@pytest.mark.parametrize("erro", [api_error(500), api_error(429), SheetsError("x"), ValueError()])
def test_outros_erros_nao_sao_planilha_ausente(erro):
    assert is_sheet_missing_error(erro) is False


def test_cadeia_circular_nao_trava():
    a, b = ValueError("a"), ValueError("b")
    a.__context__, b.__context__ = b, a
    assert is_sheet_missing_error(a) is False


# ---------- UserSheets: gravar e ler com a planilha excluída ----------


@pytest.fixture
def ctx(repo):
    google = FakeGoogle()
    google.nova("S1")
    google.nova("S2")
    return UserSheets(FakeCredentials(), repo, SCHEMA, client_factory=google.factory), google


async def test_append_e_registros_normais(ctx):
    us, _ = ctx
    assert await us.append_pagamento(1, pagamento(), "Maria", AGORA, "id-1") is True
    assert len(await us.registros(1)) == 1
    assert await us.registros(2) == []


def quebrar(google, sheet_id, erro):
    ws = google.planilhas[sheet_id].abas[SCHEMA.aba]

    def falha(*_a, **_kw):
        raise erro

    ws.append_row = falha
    ws.get_all_values = falha
    ws.row_values = falha
    ws.col_values = falha


@pytest.mark.parametrize("erro", [api_error(404), gspread.exceptions.SpreadsheetNotFound("x")])
async def test_gravar_em_planilha_excluida(ctx, erro):
    us, google = ctx
    w1 = await us.writer(1)
    quebrar(google, "S1", erro)
    with pytest.raises(SheetMissing):
        await us.append_pagamento(1, pagamento(), "Maria", AGORA, "id-1")
    assert await us.writer(1) is not w1  # cache descartado (forget)


async def test_ler_planilha_excluida(ctx):
    us, google = ctx
    await us.gastos(1)
    quebrar(google, "S1", api_error(404))
    with pytest.raises(SheetMissing):
        await us.registros(1)


async def test_outros_erros_propagam(ctx):
    us, google = ctx
    await us.writer(1)
    quebrar(google, "S1", api_error(500))
    with pytest.raises(SheetsError):
        await us.append_pagamento(1, pagamento(), "Maria", AGORA, "id-1")


# ---------- SheetCreator.recreate ----------

CRIADA = {"spreadsheetId": "NEW2", "sheets": [{"properties": {"sheetId": 0, "title": "Gastos"}}]}


async def no_sleep(_s):
    return None


@respx.mock
async def test_recreate_troca_a_planilha(repo):
    create = respx.post(SHEETS_API).mock(return_value=httpx.Response(200, json=CRIADA))
    respx.post(f"{SHEETS_API}/NEW2:batchUpdate").mock(return_value=httpx.Response(200, json={}))
    creator = SheetCreator(
        FakeCredentials(),
        repo,
        SCHEMA,
        "America/Sao_Paulo",
        http=httpx.AsyncClient(),
        sleep=no_sleep,
    )
    assert await creator.recreate(1) == "NEW2"
    assert repo.get_sheet(1) == "NEW2"
    assert create.call_count == 1
    assert repo.get_sheet(2) == "S2"


# ---------- SheetRecovery ----------


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"message_id": 50}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append({"chat_id": chat_id, "message_id": message_id, "text": text})
        return {}

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answers.append({"id": callback_query_id, "text": text})
        return True


class FakeCreator:
    def __init__(self, exc=None):
        self.exc, self.calls = exc, []

    async def recreate(self, t_id):
        self.calls.append(t_id)
        if self.exc:
            raise self.exc
        return "NEW2"


class FakeUserSheets:
    def __init__(self):
        self.esquecidos = []

    def forget(self, t_id):
        self.esquecidos.append(t_id)


def recovery(exc=None):
    tg, creator, us = FakeTelegram(), FakeCreator(exc), FakeUserSheets()
    return SheetRecovery(tg, creator, us), tg, creator, us


def test_teclado_e_handles():
    assert planilha_excluida_keyboard() == {
        "inline_keyboard": [
            [
                {"text": "📄 Criar nova planilha", "callback_data": CALLBACK_RECRIAR},
                {"text": "Agora não", "callback_data": CALLBACK_MANTER},
            ]
        ]
    }
    assert (CALLBACK_RECRIAR, CALLBACK_MANTER) == ("planilha:recriar", "planilha:manter")
    assert handles(CALLBACK_RECRIAR) and handles(CALLBACK_MANTER)
    assert not handles("confirm:abc") and not handles("planilha:outra")


async def test_avisar():
    rec, tg, _, _ = recovery()
    await rec.avisar(7)
    assert tg.sent == [
        {"chat_id": 7, "text": MSG_PLANILHA_EXCLUIDA, "reply_markup": planilha_excluida_keyboard()}
    ]


async def test_recriar():
    rec, tg, creator, us = recovery()
    await rec.handle_callback("cb1", 1, 7, 50, CALLBACK_RECRIAR)
    assert creator.calls == [1]
    assert us.esquecidos == [1]
    assert tg.edits == [
        {
            "chat_id": 7,
            "message_id": 50,
            "text": MSG_PLANILHA_RECRIADA.format(url=sheet_url("NEW2")),
        }
    ]
    assert tg.answers == [{"id": "cb1", "text": MSG_CALLBACK_PLANILHA_CRIADA}]


async def test_manter():
    rec, tg, creator, _ = recovery()
    await rec.handle_callback("cb1", 1, 7, 50, CALLBACK_MANTER)
    assert creator.calls == []
    assert tg.edits == [{"chat_id": 7, "message_id": 50, "text": MSG_PLANILHA_NAO_RECRIADA}]
    assert tg.answers == [{"id": "cb1", "text": None}]


async def test_recriar_sem_acesso():
    rec, tg, _, _ = recovery(ReconnectRequired())
    await rec.handle_callback("cb1", 1, 7, 50, CALLBACK_RECRIAR)
    assert tg.edits == [{"chat_id": 7, "message_id": 50, "text": MSG_RECONECTAR}]
    assert tg.answers == [{"id": "cb1", "text": None}]


async def test_recriar_falha_mantem_botoes():
    rec, tg, _, us = recovery(SheetsError("google fora"))
    await rec.handle_callback("cb1", 1, 7, 50, CALLBACK_RECRIAR)
    assert tg.edits == []
    assert us.esquecidos == []
    assert tg.answers == [{"id": "cb1", "text": MSG_PLANILHA_FALHA_CRIAR}]


async def test_callback_desconhecido():
    rec, tg, creator, _ = recovery()
    await rec.handle_callback("cb1", 1, 7, 50, "planilha:outra")
    assert creator.calls == [] and tg.edits == []
    assert tg.answers == [{"id": "cb1", "text": None}]
