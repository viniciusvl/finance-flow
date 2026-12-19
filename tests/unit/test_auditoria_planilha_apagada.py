"""Item 15: planilha apagada ou na lixeira do Drive é detectada e a pessoa é avisada."""

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app import messages as M
from app.crypto import TokenCipher
from app.drive_check import DRIVE_FILES_API, DriveChecker
from app.sheet_recovery import SheetRecovery, planilha_excluida_keyboard
from app.sheet_schema import SheetSchema
from app.user_sheets import SheetMissing, UserSheets
from app.users import UserRepository
from tests.acceptance.test_t25_planilha_por_usuario import FakeCredentials, FakeGoogle
from tests.unit.auditoria_fakes import USER, FakeTelegram, make_bot, text_update

SCHEMA = SheetSchema.load("config/planilha.yaml")


# --- checagem no Drive ---------------------------------------------------------------------------


@respx.mock
@pytest.mark.parametrize(
    ("resposta", "esperado"),
    [
        (httpx.Response(200, json={"id": "S1", "trashed": True}), "lixeira"),
        (httpx.Response(404, json={"error": {"code": 404}}), "apagada"),
        (httpx.Response(200, json={"id": "S1", "trashed": False}), "ok"),
        (httpx.Response(500, json={}), None),
    ],
)
async def test_drive_checker_classifica_a_planilha(resposta, esperado):
    rota = respx.get(f"{DRIVE_FILES_API}/S1").mock(return_value=resposta)

    assert await DriveChecker().estado("tok", "S1") == esperado
    pedido = rota.calls[0].request
    assert pedido.headers["Authorization"] == "Bearer tok"
    assert "trashed" in pedido.url.params["fields"]


# --- UserSheets ----------------------------------------------------------------------------------


class DriveFake:
    def __init__(self, estado="ok"):
        self.estado_atual = estado
        self.chamadas = []

    async def estado(self, token, sheet_id):
        self.chamadas.append(sheet_id)
        return self.estado_atual


@pytest.fixture
def user_sheets(tmp_path):
    repo = UserRepository(str(tmp_path / "bot.db"), TokenCipher([Fernet.generate_key().decode()]))
    repo.init()
    repo.upsert_user(1)
    repo.set_sheet(1, "S1")
    google = FakeGoogle()
    google.nova("S1")
    agora = [0.0]
    drive = DriveFake()
    us = UserSheets(
        FakeCredentials(),
        repo,
        SCHEMA,
        client_factory=google.factory,
        drive=drive,
        monotonic=lambda: agora[0],
    )
    return us, drive, agora


async def test_planilha_ok_e_verificada_no_maximo_a_cada_5_minutos(user_sheets):
    us, drive, agora = user_sheets

    await us.registros(1)
    await us.registros(1)
    assert drive.chamadas == ["S1"]

    agora[0] += 301
    await us.registros(1)
    assert drive.chamadas == ["S1", "S1"]


@pytest.mark.parametrize("estado", ["lixeira", "apagada"])
async def test_planilha_na_lixeira_ou_apagada_vira_sheet_missing(user_sheets, estado):
    us, drive, agora = user_sheets
    await us.registros(1)
    drive.estado_atual = estado
    agora[0] += 301

    with pytest.raises(SheetMissing) as info:
        await us.registros(1)

    assert info.value.motivo == estado
    # Sem cache positivo: a próxima chamada confere de novo.
    with pytest.raises(SheetMissing):
        await us.verificar(1)
    assert len(drive.chamadas) == 3


async def test_falha_ao_consultar_o_drive_nao_bloqueia_nem_fica_em_cache(user_sheets):
    us, drive, _ = user_sheets
    drive.estado_atual = None

    await us.registros(1)
    await us.registros(1)

    assert len(drive.chamadas) == 2


# --- bot -----------------------------------------------------------------------------------------


class SheetsApagada:
    def __init__(self):
        self.verificacoes = 0

    async def verificar(self, t_id):
        self.verificacoes += 1
        raise SheetMissing("planilha na lixeira", motivo="lixeira")

    async def ano(self, t_id):
        raise SheetMissing("planilha na lixeira", motivo="lixeira")

    async def registros(self, t_id):
        raise SheetMissing("planilha na lixeira", motivo="lixeira")

    def forget(self, t_id):
        pass


class Users:
    def get_tokens(self, t_id):
        return object()

    def get_sheet(self, t_id):
        return "S-APAGADA"


class Connect:
    def sheet_link(self, t_id):
        return "https://docs.google.com/spreadsheets/d/S-APAGADA/edit"


class Creator:
    def __init__(self):
        self.calls = []

    async def ensure_sheet(self, t_id):
        self.calls.append(t_id)
        return "S-APAGADA", False


class Cloner:
    def __init__(self):
        self.garantidos = []

    async def garantir_para_ano(self, t_id, ano):
        self.garantidos.append(ano)
        return "x", None


def bot_com_planilha_apagada(**kwargs):
    telegram = FakeTelegram()
    recovery = SheetRecovery(telegram, None, None)
    bot, deps = make_bot(
        telegram=telegram,
        sheets=SheetsApagada(),
        users=Users(),
        connect=Connect(),
        recovery=recovery,
        creator=Creator(),
        cloner=Cloner(),
        **kwargs,
    )
    return bot, deps


def aviso_de_planilha_apagada(telegram):
    return {"text": M.MSG_PLANILHA_EXCLUIDA, "reply_markup": planilha_excluida_keyboard()}


async def test_comando_planilha_com_planilha_apagada_oferece_criar_outra():
    bot, deps = bot_com_planilha_apagada()

    await bot.handle_update(text_update("/planilha"))

    assert deps["telegram"].sent == [aviso_de_planilha_apagada(deps["telegram"])]
    assert "S-APAGADA" not in str(deps["telegram"].sent)


async def test_criar_planilha_com_planilha_apagada_nao_manda_link_morto():
    bot, deps = bot_com_planilha_apagada()

    await bot.handle_update(text_update("/criar_planilha"))

    assert deps["telegram"].sent == [aviso_de_planilha_apagada(deps["telegram"])]
    assert bot.creator.calls == []
    assert bot.cloner.garantidos == []


class ChatAgent:
    async def answer(self, texto, recebido_em, ctx, carregar):
        await carregar()
        return "nunca chega aqui"


async def test_conversa_com_planilha_apagada_usa_o_aviso_da_recuperacao():
    from app.router import Intencao
    from tests.unit.auditoria_fakes import FakeRouter

    bot, deps = bot_com_planilha_apagada(
        chat_agent=ChatAgent(), router=FakeRouter(Intencao.LEITURA)
    )

    await bot.handle_update(text_update("quanto gastei?"))

    assert deps["telegram"].sent[-1] == aviso_de_planilha_apagada(deps["telegram"])


def test_mensagem_explica_lixeira_e_oferece_planilha_nova():
    texto = M.MSG_PLANILHA_EXCLUIDA
    assert "lixeira" in texto and "restaure" in texto
    assert USER  # fixture compartilhada importada
