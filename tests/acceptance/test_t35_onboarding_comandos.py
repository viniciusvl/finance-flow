"""Aceite da T35: onboarding antes de processar e menu de comandos.

Spec: specs/tasks/t35-onboarding-e-comandos.md
"""

import re
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app import messages as M
from app.bot import BotService
from app.onboarding import COMANDOS_DONO, COMANDOS_MULTIUSUARIO, comandos_do_bot
from app.payment import Pagamento
from app.payment_extractor import ResultadoExtracao
from app.router import Intencao, Rota
from app.sheets import SheetsError
from app.telegram_api import TelegramClient

pytestmark = pytest.mark.task("T35")

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
MSG_TS = 1797000000
USER = 111


def pagamento() -> Pagamento:
    return Pagamento(
        metodo_pagamento="pix",
        data=date(2026, 12, 13),
        hora=time(14, 7),
        valor_compra=Decimal("35"),
        moeda="BRL",
        categoria="alimentação",
        descricao="almoço",
    )


# --- fakes ---------------------------------------------------------------------------------------


class FakeTelegram:
    def __init__(self):
        self.sent, self.downloads = [], []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"message_id": 99}

    async def download_file(self, file_id):
        self.downloads.append(file_id)
        return b"AUDIO"


class FakeRouter:
    def __init__(self):
        self.calls = []

    async def route(self, texto):
        self.calls.append(texto)
        return Rota(Intencao.ESCRITA, 0.9, origem="jev")


class FakeExtractor:
    def __init__(self):
        self.calls = []

    async def extract(self, texto, recebido_em):
        self.calls.append(texto)
        return ResultadoExtracao(pagamento=pagamento())


class FakeTranscriber:
    def __init__(self):
        self.calls = []

    async def transcribe(self, audio, filename):
        self.calls.append(filename)
        return "gastei 35 no almoço"


class FakeStore:
    def __init__(self):
        self.items = {}

    def save(self, chat_id, user_id, expense):
        pending_id = f"id{len(self.items) + 1}"
        self.items[pending_id] = object()
        return pending_id


class FakeSheets:
    def __init__(self):
        self.reads = []

    async def append_pagamento(self, *args, **kwargs):
        return True

    async def registros(self, t_id):
        self.reads.append(t_id)
        return []

    def forget(self, t_id):
        pass


class FakeRecovery:
    async def avisar(self, chat_id):
        pass

    async def handle_callback(self, *args):
        pass


class FakeConnect:
    def __init__(self, sheet="https://docs.google.com/planilha"):
        self._sheet = sheet
        self.calls = []

    async def link(self, t_id):
        self.calls.append(("link", t_id))
        return "https://g.example/link"

    def disconnect(self, t_id):
        self.calls.append(("disconnect", t_id))
        return True

    def sheet_link(self, t_id):
        self.calls.append(("sheet_link", t_id))
        return self._sheet


class FakeUsers:
    """Repositório de usuários com tokens/planilha controlados pelo teste."""

    def __init__(self, tokens="refresh", sheet_id="sheet-1"):
        self.tokens, self.sheet_id = tokens, sheet_id

    def get_tokens(self, t_id):
        if t_id != USER:
            return None
        return None if self.tokens is None else object()

    def get_sheet(self, t_id):
        return self.sheet_id


class FakeCreator:
    def __init__(self, sheet_id="sheet-novo", criada=True, exc=None):
        self._sheet_id, self._criada, self._exc = sheet_id, criada, exc
        self.calls = []

    async def ensure_sheet(self, t_id):
        self.calls.append(t_id)
        if self._exc:
            raise self._exc
        return self._sheet_id, self._criada


def make_bot(**overrides):
    deps = dict(
        telegram=FakeTelegram(),
        transcriber=FakeTranscriber(),
        router=FakeRouter(),
        extractor=FakeExtractor(),
        read_agent=None,
        store=FakeStore(),
        writer=None,
    )
    multi = dict(
        sheets=FakeSheets(),
        recovery=FakeRecovery(),
        connect=FakeConnect(),
        users=FakeUsers(),
        creator=FakeCreator(),
    )
    for key in list(overrides):
        if key in multi:
            multi[key] = overrides.pop(key)
    deps.update(overrides)
    bot = BotService(
        **deps,
        allowed_user_ids={USER},
        timezone="America/Sao_Paulo",
        clock=lambda: NOW,
        **multi,
    )
    return bot, {**deps, **multi}


def text_update(text, user_id=USER):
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


def voice_update(user_id=USER):
    return {
        "update_id": 2,
        "message": {
            "message_id": 11,
            "date": MSG_TS,
            "from": {"id": user_id, "first_name": "Vini"},
            "chat": {"id": user_id},
            "voice": {"file_id": "voice-1"},
        },
    }


# --- gate antes de processar ---------------------------------------------------------------------


async def test_sem_conta_recebe_onboarding_sem_chamar_llm():
    bot, deps = make_bot(users=FakeUsers(tokens=None))
    await bot.handle_update(text_update("gastei 35 no almoço"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_ONBOARDING
    assert deps["router"].calls == []
    assert deps["extractor"].calls == []


async def test_conectado_sem_planilha_recebe_onboarding_de_planilha():
    bot, deps = make_bot(users=FakeUsers(tokens="refresh", sheet_id=None))
    await bot.handle_update(text_update("gastei 35 no almoço"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_ONBOARDING_SEM_PLANILHA
    assert deps["extractor"].calls == []


async def test_audio_de_quem_nao_tem_conta_nao_e_transcrito():
    bot, deps = make_bot(users=FakeUsers(tokens=None))
    await bot.handle_update(voice_update())

    assert deps["telegram"].sent[-1]["text"] == M.MSG_ONBOARDING
    assert deps["telegram"].downloads == []
    assert deps["transcriber"].calls == []


async def test_pronto_segue_o_fluxo_normal():
    bot, deps = make_bot()
    await bot.handle_update(text_update("gastei 35 no almoço"))

    assert deps["router"].calls == ["gastei 35 no almoço"]
    assert deps["extractor"].calls == ["gastei 35 no almoço"]
    assert "Confirme o pagamento" in deps["telegram"].sent[-1]["text"]


# --- comandos ------------------------------------------------------------------------------------


async def test_google_mostra_link_mesmo_sem_conta():
    bot, deps = make_bot(users=FakeUsers(tokens=None))
    await bot.handle_update(text_update("/google"))

    assert deps["connect"].calls == [("link", USER)]
    assert deps["telegram"].sent[-1]["text"] == M.MSG_CONECTAR.format(url="https://g.example/link")


@pytest.mark.parametrize("cmd", ["/conectar", "/Google", "/google@FinanceFlowBot"])
async def test_google_aceita_apelidos_e_variacoes(cmd):
    bot, deps = make_bot(users=FakeUsers(tokens=None))
    await bot.handle_update(text_update(cmd))

    assert deps["connect"].calls == [("link", USER)]


async def test_criar_planilha_sem_conta_pede_google():
    bot, deps = make_bot(users=FakeUsers(tokens=None))
    await bot.handle_update(text_update("/criar_planilha"))

    assert deps["creator"].calls == []
    assert deps["telegram"].sent[-1]["text"] == M.MSG_ONBOARDING


async def test_criar_planilha_cria_e_manda_link():
    bot, deps = make_bot(users=FakeUsers(tokens="refresh", sheet_id=None))
    await bot.handle_update(text_update("/criar_planilha"))

    assert deps["creator"].calls == [USER]
    assert deps["telegram"].sent[-1]["text"] == M.MSG_PLANILHA_CRIADA.format(
        url="https://docs.google.com/spreadsheets/d/sheet-novo/edit"
    )


async def test_criar_planilha_aceita_hifen():
    bot, deps = make_bot(users=FakeUsers(tokens="refresh", sheet_id=None))
    await bot.handle_update(text_update("/criar-planilha"))

    assert deps["creator"].calls == [USER]


async def test_criar_planilha_existente_mostra_link():
    bot, deps = make_bot(
        users=FakeUsers(tokens="refresh", sheet_id="sheet-1"),
        creator=FakeCreator(sheet_id="sheet-1", criada=False),
    )
    await bot.handle_update(text_update("/criar_planilha"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_SUA_PLANILHA.format(
        url="https://docs.google.com/spreadsheets/d/sheet-1/edit"
    )


async def test_criar_planilha_falha_do_google():
    bot, deps = make_bot(
        users=FakeUsers(tokens="refresh", sheet_id=None),
        creator=FakeCreator(exc=SheetsError("boom")),
    )
    await bot.handle_update(text_update("/criar_planilha"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_CRIAR_PLANILHA_FALHA


async def test_comando_desconhecido_sem_conta_mostra_onboarding():
    bot, deps = make_bot(users=FakeUsers(tokens=None))
    await bot.handle_update(text_update("/xyz"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_ONBOARDING


async def test_comando_desconhecido_com_conta_mostra_ajuda():
    bot, deps = make_bot()
    await bot.handle_update(text_update("/xyz"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_HELP


# --- menu de comandos ----------------------------------------------------------------------------


def test_mensagens_citam_os_comandos_novos():
    assert "/conectar_google" in M.MSG_ONBOARDING and "/criar_planilha" in M.MSG_ONBOARDING
    for cmd in ("/conectar_google", "/criar_planilha", "/planilha", "/desconectar", "/novo"):
        assert cmd in M.MSG_HELP


def test_comandos_do_menu_sao_validos():
    comandos = comandos_do_bot(multiusuario=True)
    assert comandos == [
        {"command": c.command, "description": c.description} for c in COMANDOS_MULTIUSUARIO
    ]
    nomes = {c["command"] for c in comandos}
    assert {"conectar_google", "criar_planilha", "planilha", "desconectar", "novo", "help"} <= nomes
    for comando in comandos:
        assert re.fullmatch(r"[a-z0-9_]{1,32}", comando["command"])
        assert 3 <= len(comando["description"]) <= 256
        assert comando["description"].strip()


def test_comandos_do_modo_dono():
    assert comandos_do_bot(multiusuario=False) == [
        {"command": c.command, "description": c.description} for c in COMANDOS_DONO
    ]


class FakeHTTP:
    def __init__(self, response):
        self.response, self.calls = response, []

    async def post(self, url, json=None):
        self.calls.append((url, json))
        return FakeResponse(self.response)

    async def aclose(self):
        pass


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


async def test_set_my_commands_chama_a_bot_api():
    http = FakeHTTP({"ok": True, "result": True})
    client = TelegramClient("123:ABC", http=http)

    comandos = comandos_do_bot(multiusuario=True)
    assert await client.set_my_commands(comandos) is True

    url, payload = http.calls[0]
    assert url == "https://api.telegram.org/bot123:ABC/setMyCommands"
    assert payload == {"commands": comandos}


async def test_startup_registra_comandos_e_nao_derruba_o_app():
    from app.main import _registrar_comandos

    class Telegram:
        def __init__(self, exc=None):
            self.calls, self.exc = [], exc

        async def set_my_commands(self, commands):
            self.calls.append(commands)
            if self.exc:
                raise RuntimeError("telegram fora do ar")

    class Handler:
        def __init__(self, telegram):
            self.telegram = telegram

    telegram = Telegram()
    await _registrar_comandos(Handler(telegram), multiusuario=True)
    assert telegram.calls == [comandos_do_bot(multiusuario=True)]

    # Falha do Telegram só gera aviso; não propaga.
    await _registrar_comandos(Handler(Telegram(exc=RuntimeError())), multiusuario=False)
