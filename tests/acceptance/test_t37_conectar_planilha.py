"""Aceite da T37: conectar uma planilha existente pelo Google Picker.

Spec: specs/tasks/T37-conectar-planilha-existente.md
"""

import gspread
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import messages as M
from app.bot import BotService
from app.setup_session import SessionInfo
from app.sheet_picker import SheetInvalida, SheetPickerService, extrair_sheet_id
from app.sheet_schema import SheetSchema
from app.template_anual import ABAS

pytestmark = pytest.mark.task("T37")

BASE = "https://agents.example.com/finance-flow"
CABECALHO = ["Categoria", "Descrição", "Data", "Parcela", "Pagamento", "Valor"]


class FakeWorksheet:
    def __init__(self, titulo):
        self.title = titulo

    def row_values(self, linha):
        return [""] * 10 + list(CABECALHO)


class FakeSpreadsheet:
    def __init__(self, abas):
        self.abas = abas

    def worksheets(self):
        return list(self.abas.values())

    def worksheet(self, titulo):
        if titulo not in self.abas:
            raise gspread.exceptions.WorksheetNotFound(titulo)
        return self.abas[titulo]


def planilha_anual():
    return FakeSpreadsheet({aba: FakeWorksheet(aba) for aba in ABAS.values()})


class FakeCredentials:
    async def access_token(self, t_id):
        return "token"


class FakeUsers:
    def __init__(self):
        self.sheets = {}

    def set_sheet(self, t_id, sheet_id):
        self.sheets[t_id] = sheet_id

    def get_tokens(self, t_id):
        return object()


class FakeUserSheets:
    def __init__(self):
        self.esquecidos = []

    def forget(self, t_id):
        self.esquecidos.append(t_id)


class FakeSessions:
    def __init__(self):
        self.created, self.consumed, self.tokens = [], [], {"tok-1": 1}

    def create(self, t_id):
        self.created.append(t_id)
        token = f"tok-{len(self.created)}"
        self.tokens[token] = t_id
        return token

    def peek(self, token):
        t_id = self.tokens.get(token)
        return None if t_id is None else SessionInfo(token=token, t_id=t_id, expires_at=9e9)

    def consume(self, token):
        info = self.peek(token)
        if info is not None:
            self.tokens.pop(token, None)
        return info


def picker(spreadsheet=None, exc=None, sessions=None, users=None):
    def client(token):
        class Client:
            def open_by_key(self, sheet_id):
                if exc is not None:
                    raise exc
                return spreadsheet

        return Client()

    return SheetPickerService(
        FakeCredentials(),
        users or FakeUsers(),
        FakeUserSheets(),
        sessions or FakeSessions(),
        SheetSchema.from_dict(
            {
                "aba": "Gastos",
                "colunas": [
                    {"nome": "Data", "campo": "data", "tipo": "data"},
                    {"nome": "Valor", "campo": "valor_compra", "tipo": "moeda"},
                    {"nome": "ID", "campo": "id", "tipo": "texto"},
                ],
            }
        ),
        base_url="https://agents.exemplo.com/finance-flow/",
        client_factory=client,
    )


# --- extração do ID -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        (
            "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit",
            "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
        ),
        ("1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"),
        ("https://example.com/x", None),
        ("   ", None),
        (None, None),
    ],
)
def test_extrair_sheet_id(entrada, esperado):
    assert extrair_sheet_id(entrada) == esperado


# --- serviço ------------------------------------------------------------------------------------


async def test_selecionar_valida_e_grava_a_planilha():
    users = FakeUsers()
    user_sheets = FakeUserSheets()
    svc = picker(spreadsheet=planilha_anual(), users=users)
    svc.user_sheets = user_sheets

    layout = await svc.selecionar(1, "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789")

    assert layout == "anual"
    assert users.sheets == {1: "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"}
    assert user_sheets.esquecidos == [1]


async def test_selecionar_rejeita_planilha_sem_formato():
    svc = picker(spreadsheet=FakeSpreadsheet({"Outra": FakeWorksheet("Outra")}))
    with pytest.raises(SheetInvalida):
        await svc.selecionar(1, "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789")


async def test_selecionar_sem_acesso_vira_sheet_invalida():
    svc = picker(exc=gspread.exceptions.SpreadsheetNotFound("x"))
    with pytest.raises(SheetInvalida):
        await svc.selecionar(1, "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789")


def test_link_cria_sessao():
    sessions = FakeSessions()
    svc = picker(sessions=sessions)
    assert svc.link(1) == "https://agents.exemplo.com/finance-flow/planilha/escolher?s=tok-1"
    assert sessions.created == [1]


# --- rotas ---------------------------------------------------------------------------------------


class FakeOAuth:
    def authorization_url(self, state, code_challenge):
        return "https://accounts.google.com/x"


class FakeStates:
    def peek(self, token):
        return None

    def consume(self, token):
        return None


def build_app(picker_service, api_key="api-key", client_id="client-id"):
    from app.web_login import LoginDeps, build_login_router

    notificados = []

    async def notify(t_id, texto):
        notificados.append((t_id, texto))

    deps = LoginDeps(
        states=FakeStates(),
        oauth=FakeOAuth(),
        users=FakeUsers(),
        sessions=FakeSessions(),
        creator=None,
        notify=notify,
        base_path="/finance-flow",
        picker=picker_service,
        google_client_id=client_id,
        google_api_key=api_key,
        google_project_number="123",
    )
    app = FastAPI()
    app.include_router(build_login_router(deps))
    return TestClient(app), deps, notificados


def test_tela_do_picker_mostra_client_id_e_api_key():
    app, deps, _ = build_app(picker(spreadsheet=planilha_anual()))
    resp = app.get("/planilha/escolher", params={"s": "tok-1"})
    assert resp.status_code == 200
    assert "client-id" in resp.text
    assert "api-key" in resp.text
    assert "google.picker" in resp.text
    assert "tok-1" in resp.text


def test_tela_do_picker_sem_sessao_expirada():
    app, _, _ = build_app(picker(spreadsheet=planilha_anual()))
    resp = app.get("/planilha/escolher", params={"s": "nao-existe"})
    assert resp.status_code == 400
    assert "expirado" in resp.text


def test_tela_do_picker_sem_configuracao():
    app, _, _ = build_app(picker(spreadsheet=planilha_anual()), api_key="")
    resp = app.get("/planilha/escolher", params={"s": "tok-1"})
    assert resp.status_code == 503
    assert "não está configurado" in resp.text


def test_selecionar_conecta_e_avisa_no_telegram():
    app, deps, notificados = build_app(picker(spreadsheet=planilha_anual()))
    resp = app.post(
        "/planilha/selecionar",
        data={"s": "tok-1", "sheet_id": "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"},
    )
    assert resp.status_code == 200
    assert "Planilha conectada" in resp.text
    assert notificados and notificados[0][0] == 1
    assert "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789" in notificados[0][1]


def test_selecionar_planilha_invalida_mostra_erro_e_permite_tentar_de_novo():
    app, _, _ = build_app(picker(spreadsheet=FakeSpreadsheet({"Outra": FakeWorksheet("Outra")})))
    resp = app.post(
        "/planilha/selecionar",
        data={"s": "tok-1", "sheet_id": "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"},
    )
    assert resp.status_code == 400
    assert "não suportada" in resp.text
    assert "/planilha/escolher" in resp.text


# --- bot -----------------------------------------------------------------------------------------


class FakeTelegram:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append(text)
        return {}


class FakePicker:
    def link(self, t_id):
        return "/finance-flow/planilha/escolher?s=tok-1"


def make_bot(tokens="refresh"):
    users = FakeUsers()
    users.get_tokens = lambda t_id: object() if tokens else None
    bot = BotService(
        telegram=FakeTelegram(),
        transcriber=None,
        router=None,
        extractor=None,
        read_agent=None,
        store=None,
        writer=None,
        allowed_user_ids={1},
        sheets=object(),
        connect=None,
        users=users,
        picker=FakePicker(),
    )
    return bot


def text_update(text):
    return {
        "message": {
            "message_id": 1,
            "date": 1797000000,
            "from": {"id": 1},
            "chat": {"id": 1},
            "text": text,
        }
    }


async def test_comando_usar_planilha_envia_link():
    bot = make_bot()
    await bot.handle_update(text_update("/usar_planilha"))
    assert bot.telegram.sent[-1] == M.MSG_ESCOLHER_PLANILHA.format(
        url="/finance-flow/planilha/escolher?s=tok-1"
    )


async def test_comando_trocar_planilha_envia_link():
    bot = make_bot()
    await bot.handle_update(text_update("/trocar-planilha"))
    assert bot.telegram.sent[-1] == M.MSG_TROCAR_PLANILHA.format(
        url="/finance-flow/planilha/escolher?s=tok-1"
    )


def test_comando_trocar_planilha_no_menu():
    from app.onboarding import comandos_do_bot

    assert "trocar_planilha" in {c["command"] for c in comandos_do_bot(True)}


async def test_comando_usar_planilha_sem_conta_pede_google():
    bot = make_bot(tokens=None)
    await bot.handle_update(text_update("/usar_planilha"))
    assert bot.telegram.sent[-1] == M.MSG_ONBOARDING
