"""Aceite da T26: modo multiusuário ligado ao bot. Spec: specs/tasks/T26-multiusuario-bot.md"""

from datetime import date, datetime, time
from decimal import Decimal
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import messages as M
from app.bot import BotService
from app.config import Settings
from app.crypto import TokenCipher
from app.google_credentials import ReconnectRequired
from app.oauth_state import OAuthStateStore
from app.payment import Pagamento
from app.payment_extractor import ResultadoExtracao
from app.pending_store import PendingExpense
from app.queries import ReadError
from app.router import Intencao, Rota
from app.sheet_creator import sheet_url
from app.sheet_recovery import CALLBACK_MANTER, CALLBACK_RECRIAR
from app.sheets import SheetsError
from app.user_sheets import SheetMissing, SheetNotCreated
from app.users import UserRepository

pytestmark = pytest.mark.task("T26")

NOW = datetime(2026, 10, 9, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
MSG_TS = 1791504000
OWNER = 111
BASE = "https://agents.example.com/finance-flow"


def pagamento(**kw):
    data = dict(
        metodo_pagamento="pix",
        data=date(2026, 10, 9),
        hora=time(14, 7),
        valor_compra=Decimal("35"),
        moeda="BRL",
        categoria="alimentação",
        descricao="almoço",
    )
    data.update(kw)
    return Pagamento(**data)


# --- fakes ---------------------------------------------------------------------------------------


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"message_id": 99}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append({"chat_id": chat_id, "message_id": message_id, "text": text})
        return {}

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answers.append({"id": callback_query_id, "text": text})
        return True

    async def download_file(self, file_id):
        return b"AUDIO"


class FakeRouter:
    def __init__(self, intencao=Intencao.ESCRITA):
        self.intencao = intencao

    async def route(self, texto):
        return Rota(self.intencao, 0.9, origem="jev")


class FakeExtractor:
    async def extract(self, texto, recebido_em):
        return ResultadoExtracao(pagamento=pagamento())


class FakeReadAgent:
    def __init__(self, exc=None):
        self.calls, self.exc = [], exc

    async def answer(self, pergunta, agora, registros=None):
        self.calls.append({"pergunta": pergunta, "registros": registros})
        if self.exc:
            raise self.exc
        return "💰 Total: R$ 10,00"


class FakeStore:
    def __init__(self):
        self.items = {}

    def save(self, chat_id, user_id, expense):
        pending_id = f"id{len(self.items) + 1}"
        self.items[pending_id] = PendingExpense(pending_id, chat_id, user_id, expense, 0.0)
        return pending_id

    def get(self, pending_id):
        return self.items.get(pending_id)

    def delete(self, pending_id):
        return self.items.pop(pending_id, None) is not None


class FakeSheets:
    def __init__(self, append_exc=None, read_exc=None, registros=("R1", "R2")):
        self.appends, self.reads, self.forgotten = [], [], []
        self.append_exc, self.read_exc, self._registros = append_exc, read_exc, list(registros)

    async def append_pagamento(self, t_id, pagamento, usuario, registrado_em, id_gasto):
        self.appends.append({"t_id": t_id, "usuario": usuario, "em": registrado_em, "id": id_gasto})
        if self.append_exc:
            raise self.append_exc
        return True

    async def registros(self, t_id):
        self.reads.append(t_id)
        if self.read_exc:
            raise self.read_exc
        return self._registros

    def forget(self, t_id):
        self.forgotten.append(t_id)


class FakeRecovery:
    def __init__(self):
        self.avisos, self.callbacks = [], []

    async def avisar(self, chat_id):
        self.avisos.append(chat_id)

    async def handle_callback(self, callback_id, t_id, chat_id, message_id, data):
        self.callbacks.append((callback_id, t_id, chat_id, message_id, data))


class FakeConnect:
    def __init__(self, link="https://g.example/link", disconnected=True, sheet=None):
        self._link, self._disc, self._sheet = link, disconnected, sheet
        self.calls = []

    async def link(self, t_id):
        self.calls.append(("link", t_id))
        return self._link

    def disconnect(self, t_id):
        self.calls.append(("disconnect", t_id))
        return self._disc

    def sheet_link(self, t_id):
        self.calls.append(("sheet_link", t_id))
        return self._sheet


def make_bot(**overrides):
    deps = dict(
        telegram=FakeTelegram(),
        transcriber=None,
        router=FakeRouter(),
        extractor=FakeExtractor(),
        read_agent=FakeReadAgent(),
        store=FakeStore(),
        writer=None,
    )
    multi = dict(sheets=FakeSheets(), recovery=FakeRecovery(), connect=FakeConnect())
    for key in list(overrides):
        if key in multi:
            multi[key] = overrides.pop(key)
    deps.update(overrides)
    bot = BotService(
        **deps,
        allowed_user_ids={OWNER},
        timezone="America/Sao_Paulo",
        clock=lambda: NOW,
        **multi,
    )
    return bot, {**deps, **multi}


def text_update(text, user_id=OWNER):
    return {
        "update_id": 1,
        "message": {
            "message_id": 10,
            "date": MSG_TS,
            "from": {"id": user_id, "first_name": "Vini"},
            "chat": {"id": user_id},
            "text": text,
        },
    }


def callback_update(data, user_id=OWNER):
    return {
        "update_id": 3,
        "callback_query": {
            "id": "cb1",
            "from": {"id": user_id, "first_name": "Vini", "last_name": "Victor"},
            "message": {"message_id": 20, "chat": {"id": OWNER}},
            "data": data,
        },
    }


async def pending(bot, deps):
    await bot.handle_update(text_update("gastei 35 no almoço"))
    return next(iter(deps["store"].items))


# --- comandos ------------------------------------------------------------------------------------


async def test_conectar_envia_link():
    bot, deps = make_bot()
    await bot.handle_update(text_update("/conectar"))
    assert deps["connect"].calls == [("link", OWNER)]
    assert deps["telegram"].sent[-1]["text"] == M.MSG_CONECTAR.format(url="https://g.example/link")


@pytest.mark.parametrize("cmd", ["/Conectar", "/conectar@FinanceFlowBot", "/conectar agora"])
async def test_conectar_variacoes(cmd):
    bot, deps = make_bot()
    await bot.handle_update(text_update(cmd))
    assert deps["connect"].calls == [("link", OWNER)]


@pytest.mark.parametrize("ok,msg", [(True, "MSG_DESCONECTADO"), (False, "MSG_NAO_CONECTADO")])
async def test_desconectar(ok, msg):
    bot, deps = make_bot(connect=FakeConnect(disconnected=ok))
    await bot.handle_update(text_update("/desconectar"))
    assert deps["connect"].calls == [("disconnect", OWNER)]
    assert deps["telegram"].sent[-1]["text"] == getattr(M, msg)


async def test_planilha_com_e_sem_link():
    bot, deps = make_bot(connect=FakeConnect(sheet="https://docs.google.com/x"))
    await bot.handle_update(text_update("/planilha"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_SUA_PLANILHA.format(
        url="https://docs.google.com/x"
    )
    bot, deps = make_bot()
    await bot.handle_update(text_update("/planilha"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_PRECISA_CONECTAR


def test_mensagens_novas():
    assert "{url}" in M.MSG_CONECTAR and "{url}" in M.MSG_SUA_PLANILHA
    assert "/conectar" in M.MSG_PRECISA_CONECTAR
    for cmd in ("/conectar", "/planilha", "/desconectar"):
        assert cmd in M.MSG_HELP


async def test_comando_desconhecido_mostra_ajuda():
    bot, deps = make_bot()
    await bot.handle_update(text_update("/xyz"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_HELP


async def test_allowlist_continua_valendo():
    bot, deps = make_bot()
    await bot.handle_update(text_update("/conectar", user_id=999))
    assert deps["connect"].calls == []
    assert "999" in deps["telegram"].sent[-1]["text"]


# --- confirmação ---------------------------------------------------------------------------------


async def test_confirmar_grava_na_planilha_do_usuario():
    bot, deps = make_bot()
    pid = await pending(bot, deps)
    await bot.handle_update(callback_update(f"confirm:{pid}"))
    assert deps["sheets"].appends == [
        {"t_id": OWNER, "usuario": "Vini Victor", "em": NOW, "id": pid}
    ]
    assert pid not in deps["store"].items
    assert deps["telegram"].answers[-1]["text"] == M.MSG_CALLBACK_SAVED


async def test_confirmar_planilha_excluida_avisa_e_mantem_pendente():
    bot, deps = make_bot(sheets=FakeSheets(append_exc=SheetMissing("404")))
    pid = await pending(bot, deps)
    await bot.handle_update(callback_update(f"confirm:{pid}"))
    assert deps["recovery"].avisos == [OWNER]
    assert pid in deps["store"].items
    assert deps["telegram"].answers[-1]["text"] == M.MSG_SAVE_FAILED


@pytest.mark.parametrize("exc", [SheetNotCreated("sem"), ReconnectRequired("expirou")])
async def test_confirmar_sem_conexao_pede_conectar(exc):
    bot, deps = make_bot(sheets=FakeSheets(append_exc=exc))
    pid = await pending(bot, deps)
    await bot.handle_update(callback_update(f"confirm:{pid}"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_PRECISA_CONECTAR
    assert pid in deps["store"].items
    assert deps["telegram"].answers[-1]["text"] == M.MSG_SAVE_FAILED


async def test_confirmar_erro_generico_da_planilha():
    bot, deps = make_bot(sheets=FakeSheets(append_exc=SheetsError("boom")))
    pid = await pending(bot, deps)
    await bot.handle_update(callback_update(f"confirm:{pid}"))
    assert pid in deps["store"].items
    assert deps["telegram"].answers[-1]["text"] == M.MSG_SAVE_FAILED
    assert deps["recovery"].avisos == []


# --- leitura -------------------------------------------------------------------------------------


async def test_leitura_usa_registros_do_usuario():
    bot, deps = make_bot(router=FakeRouter(Intencao.LEITURA))
    await bot.handle_update(text_update("quanto gastei hoje?"))
    assert deps["sheets"].reads == [OWNER]
    assert deps["read_agent"].calls == [
        {"pergunta": "quanto gastei hoje?", "registros": ["R1", "R2"]}
    ]
    assert deps["telegram"].sent[-1]["text"] == "💰 Total: R$ 10,00"


async def test_leitura_planilha_excluida():
    bot, deps = make_bot(
        router=FakeRouter(Intencao.LEITURA), sheets=FakeSheets(read_exc=SheetMissing("x"))
    )
    await bot.handle_update(text_update("quanto gastei?"))
    assert deps["recovery"].avisos == [OWNER]
    assert deps["read_agent"].calls == []


@pytest.mark.parametrize("exc", [SheetNotCreated("sem"), ReconnectRequired("expirou")])
async def test_leitura_sem_conexao(exc):
    bot, deps = make_bot(router=FakeRouter(Intencao.LEITURA), sheets=FakeSheets(read_exc=exc))
    await bot.handle_update(text_update("quanto gastei?"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_PRECISA_CONECTAR


async def test_leitura_erro_do_agente():
    bot, deps = make_bot(
        router=FakeRouter(Intencao.LEITURA), read_agent=FakeReadAgent(exc=ReadError("x"))
    )
    await bot.handle_update(text_update("quanto gastei?"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_LEITURA_FAILED


# --- callbacks de recuperação --------------------------------------------------------------------


@pytest.mark.parametrize("data", [CALLBACK_RECRIAR, CALLBACK_MANTER])
async def test_callbacks_planilha_vao_para_recovery(data):
    bot, deps = make_bot()
    await bot.handle_update(callback_update(data))
    assert deps["recovery"].callbacks == [("cb1", OWNER, OWNER, 20, data)]


async def test_callback_planilha_fora_da_allowlist():
    bot, deps = make_bot()
    await bot.handle_update(callback_update(CALLBACK_RECRIAR, user_id=999))
    assert deps["recovery"].callbacks == []


# --- ConnectService ------------------------------------------------------------------------------


@pytest.fixture
def connect_parts(tmp_path):
    from app.connect import ConnectService

    cipher = TokenCipher([Fernet.generate_key().decode()])
    db = str(tmp_path / "bot.db")
    states = OAuthStateStore(db, cipher)
    states.init()
    users = UserRepository(db, cipher)
    users.init()
    sheets = FakeSheets()
    return ConnectService(states, users, sheets, BASE), states, users, sheets


async def test_connect_link_cria_state_valido(connect_parts):
    service, states, _, _ = connect_parts
    url = await service.link(OWNER)
    parsed = urlparse(url)
    assert url.startswith(f"{BASE}/conectar?t=")
    token = parse_qs(parsed.query)["t"][0]
    info = states.peek(token)
    assert info is not None and info.t_id == OWNER


def test_connect_disconnect_e_sheet_link(connect_parts):
    service, _, users, sheets = connect_parts
    assert service.disconnect(OWNER) is False
    users.upsert_user(OWNER, nome="Vini")
    users.save_tokens(OWNER, "refresh-x")
    users.set_sheet(OWNER, "SHEET123")
    assert service.sheet_link(OWNER) == sheet_url("SHEET123")
    assert service.disconnect(OWNER) is True
    assert users.get_tokens(OWNER) is None
    assert users.get_sheet(OWNER) is None
    assert service.sheet_link(OWNER) is None
    assert OWNER in sheets.forgotten


# --- ReadAgent com registros ---------------------------------------------------------------------


async def test_read_agent_usa_registros_passados():
    from app.read_agent import ReadAgent

    class Repo:
        def registros(self):
            raise AssertionError("não deveria ler do repo")

    class Msg:
        def __init__(self):
            call = type("C", (), {})()
            call.function = type("F", (), {"name": "ultimos_gastos", "arguments": '{"n": 1}'})()
            self.tool_calls = [call]
            self.content = None

    class Client:
        class chat:  # noqa: N801
            class completions:  # noqa: N801
                @staticmethod
                async def create(**kw):
                    resp = type("R", (), {})()
                    resp.choices = [type("Ch", (), {"message": Msg()})()]
                    return resp

    agent = ReadAgent(api_key="x", repo=Repo(), client=Client())
    resposta = await agent.answer("últimos gastos", NOW, registros=[])
    assert isinstance(resposta, str)


# --- create_app ----------------------------------------------------------------------------------


class NullService:
    async def handle_update(self, update):
        return None


def _settings(**kw):
    base = dict(telegram_webhook_secret="s", telegram_bot_token="t", public_base_url=BASE)
    base.update(kw)
    return Settings(_env_file=None, **base)


def test_create_app_modo_dono_sem_rotas_de_login():
    from app.main import create_app

    app = create_app(_settings(), service=NullService())
    with TestClient(app) as client:
        assert client.get("/conectar").status_code == 404
        assert client.get("/health").status_code == 200


def test_create_app_multiusuario_monta_login(tmp_path):
    from app.main import create_app
    from app.web_login import LoginDeps

    settings = _settings(
        google_oauth_client_id="cid",
        google_oauth_client_secret="csecret",
        oauth_redirect_uri=f"{BASE}/oauth/callback",
        token_encryption_keys=Fernet.generate_key().decode(),
        db_path=str(tmp_path / "bot.db"),
    )
    assert settings.multiusuario_ativo

    class States:
        def peek(self, token):
            return None

    async def notify(t_id, texto):
        return None

    deps = LoginDeps(
        states=States(), oauth=None, users=None, sessions=None, creator=None, notify=notify
    )
    app = create_app(settings, service=NullService(), login_deps=deps)
    with TestClient(app) as client:
        resp = client.get("/conectar", params={"t": "invalido"})
        assert resp.status_code == 400
        assert "/conectar" in resp.text
