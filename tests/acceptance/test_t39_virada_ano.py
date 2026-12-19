"""Aceite da T39: virada de ano em compras parceladas.

Spec: specs/tasks/T39-virada-de-ano.md
"""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app import messages as M
from app.annual_sheet import AnnualSheetCloner, titulo_com_ano
from app.bot import BotService
from app.payment import Pagamento
from app.payment_extractor import ResultadoExtracao
from app.pending_store import PendingExpense
from app.router import Intencao, Rota
from app.template_anual import (
    ABAS,
    ParcelasOutroAno,
    TemplateAnualWriter,
    dividir_parcelas,
)

pytestmark = pytest.mark.task("T39")

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
MSG_TS = 1797000000
USER = 111
CABECALHO = ["Categoria", "Descrição", "Data", "Parcela", "Pagamento", "Valor"]


def pagamento(**kw):
    dados = dict(
        metodo_pagamento="credito_parcelado",
        data=date(2026, 12, 13),
        hora=None,
        quant_parcelas=6,
        valor_compra=Decimal("3000"),
        moeda="BRL",
        categoria="compras gerais",
        descricao="geladeira",
    )
    dados.update(kw)
    return Pagamento(**dados)


# --- núcleo do modelo anual ----------------------------------------------------------------------


def test_dividir_parcelas_por_ano():
    por_ano = dividir_parcelas(pagamento())
    assert set(por_ano) == {2026, 2027}
    assert len(por_ano[2026]) == 1
    assert len(por_ano[2027]) == 5
    assert por_ano[2026][0][0] == date(2026, 12, 13)
    assert por_ano[2027][0][0] == date(2027, 1, 13)
    assert sum(v for _, v in por_ano[2026] + por_ano[2027]) == Decimal("3000.00")


def test_titulo_com_ano_troca_o_ano():
    # T41: o nome segue sempre o padrão do dono, "ANO - Controle de gastos".
    assert titulo_com_ano("2026 - Controle de gastos", 2027) == "2027 - Controle de gastos"
    assert titulo_com_ano("Minhas finanças", 2027) == "2027 - Controle de gastos"


class FakeWorksheet:
    def __init__(self, titulo):
        self.title = titulo
        self.grid = [["" for _ in range(7)] for _ in range(105)]
        self.grid[29] = list(CABECALHO)
        self.limpezas = []

    def row_values(self, linha):
        return [""] * 10 + list(self.grid[linha - 1])

    def get(self, intervalo, **kwargs):
        inicio = int(intervalo.split(":")[0][1:])
        fim = int(intervalo.split(":")[1][1:])
        return [list(self.grid[i - 1]) for i in range(inicio, fim + 1)]

    def update(self, range_name, values, value_input_option=None):
        linha = int(range_name.split(":")[0][1:])
        self.grid[linha - 1] = list(values[0])
        return {}

    def batch_clear(self, ranges):
        self.limpezas.append(ranges)
        for faixa in ranges:
            a, b = faixa.split(":")
            prim, ult = int(a[1:]), int(b[1:])
            for i in range(prim, ult + 1):
                self.grid[i - 1] = ["" for _ in range(7)]


class FakeSpreadsheet:
    def __init__(self, title, abas=None):
        self.title = title
        self.abas = abas or {aba: FakeWorksheet(aba) for aba in ABAS.values()}
        self.id = "id-" + title

    def worksheets(self):
        return list(self.abas.values())

    def worksheet(self, titulo):
        return self.abas[titulo]


def test_writer_recusa_parcelas_fora_do_ano_sem_gravar():
    planilha = FakeSpreadsheet("2026 - Minhas finanças 2026")
    writer = TemplateAnualWriter(planilha)

    with pytest.raises(ParcelasOutroAno) as info:
        writer.append_pagamento(pagamento(), "Vini", datetime(2026, 12, 13), "id-1")

    assert info.value.ano_atual == 2026
    assert info.value.ano_futuro == 2027
    assert len(info.value.parcelas_atuais) == 1
    assert len(info.value.parcelas_futuras) == 5
    assert planilha.abas["Dez"].grid[30][1] == ""


def test_writer_grava_parcelas_do_ano_corrente():
    planilha = FakeSpreadsheet("2026 - Minhas finanças 2026")
    writer = TemplateAnualWriter(planilha)
    por_ano = dividir_parcelas(pagamento())

    assert writer.append_parcelas(pagamento(), por_ano[2026], 6) is True
    assert planilha.abas["Dez"].grid[30][:6] == [
        "Compras gerais",
        "geladeira",
        "2026-12-13",
        6,
        "Cartão 1",
        500.0,
    ]


# --- clonagem ------------------------------------------------------------------------------------


class FakeCredentials:
    async def access_token(self, t_id):
        return "token"


class FakeUsersRepo:
    def __init__(self):
        self.sheet = "sheet-2026"
        self.por_ano = {}

    def get_sheet(self, t_id):
        return self.sheet

    def get_sheet_ano(self, t_id, ano):
        return self.por_ano.get(ano)

    def set_sheet_ano(self, t_id, ano, sheet_id):
        self.por_ano[ano] = sheet_id


class FakeDrive:
    def __init__(self, planilhas):
        self.planilhas = planilhas
        self.copias = []

    def client(self, token):
        drive = self

        class Client:
            def open_by_key(self, sheet_id):
                return drive.planilhas[sheet_id]

            def copy(self, file_id, titulo):
                drive.copias.append((file_id, titulo))
                nova = FakeSpreadsheet(titulo)
                drive.planilhas[nova.id] = nova
                return nova

        return Client()


async def test_cloner_copia_limpa_e_registra_o_ano():
    planilhas = {"sheet-2026": FakeSpreadsheet("2026 - Minhas finanças 2026")}
    planilhas["sheet-2026"].abas["Jan"].grid[30] = [
        "Mercado",
        "antigo",
        "2026-01-01",
        1,
        "Pix",
        10,
        "",
    ]
    drive = FakeDrive(planilhas)
    users = FakeUsersRepo()
    cloner = AnnualSheetCloner(FakeCredentials(), users, client_factory=drive.client)

    sheet_id, url = await cloner.criar_para_ano(1, 2027)

    assert drive.copias == [("sheet-2026", "2027 - Controle de gastos")]
    assert users.por_ano == {2027: sheet_id}
    assert sheet_id == "id-2027 - Controle de gastos"
    assert "docs.google.com/spreadsheets" in url
    nova = planilhas[sheet_id]
    assert nova.abas["Jan"].grid[30] == [""] * 7
    assert nova.abas["Jan"].limpezas


# --- bot -----------------------------------------------------------------------------------------


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"text": text, "reply_markup": reply_markup})
        return {"message_id": 99}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append({"text": text, "reply_markup": reply_markup})

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answers.append(text)
        return True


class FakeStore:
    def __init__(self):
        self.items = {}
        self.contador = 0

    def save(self, chat_id, user_id, expense):
        self.contador += 1
        pid = f"id{self.contador}"
        self.items[pid] = PendingExpense(pid, chat_id, user_id, expense, 0.0)
        return pid

    def get(self, pid):
        return self.items.get(pid)

    def delete(self, pid):
        return self.items.pop(pid, None) is not None

    def latest_for_chat(self, chat_id):
        return next(iter(self.items.values()), None)


class FakeRouter:
    async def route(self, texto):
        return Rota(Intencao.ESCRITA, 0.9, origem="jev")


class FakeExtractor:
    async def extract(self, texto, recebido_em):
        return ResultadoExtracao(pagamento=pagamento())

    async def corrigir(self, texto, atual, recebido_em):
        return ResultadoExtracao(pagamento=atual)


class FakeSheets:
    def __init__(self):
        self.ano_atual = 2026
        self.parcelas = []

    async def ano(self, t_id):
        return self.ano_atual

    async def append_pagamento(self, *args, **kwargs):
        raise ParcelasOutroAno(self.ano_atual, dividir_parcelas(args[1]))

    async def append_parcelas(self, t_id, pagamento, parcelas, total):
        self.parcelas.append((pagamento, parcelas, total))
        return True

    def forget(self, t_id):
        pass


class FakeCloner:
    def __init__(self):
        self.garantidos = []
        self.gravados = []

    async def garantir_para_ano(self, t_id, ano):
        self.garantidos.append((t_id, ano))
        return f"sheet-{ano}", f"https://docs.google.com/spreadsheets/d/sheet-{ano}/edit"

    async def gravar_parcelas(self, t_id, sheet_id, ano, pagamento, parcelas, total):
        self.gravados.append((sheet_id, ano, len(parcelas)))
        return True


class FakeUsers:
    def get_tokens(self, t_id):
        return object()

    def get_sheet(self, t_id):
        return "sheet-2026"


def make_bot():
    deps = dict(
        telegram=FakeTelegram(),
        transcriber=None,
        router=FakeRouter(),
        extractor=FakeExtractor(),
        read_agent=None,
        store=FakeStore(),
        writer=None,
    )
    bot = BotService(
        **deps,
        allowed_user_ids={USER},
        timezone="America/Sao_Paulo",
        clock=lambda: NOW,
        sheets=FakeSheets(),
        creator=None,
        users=FakeUsers(),
        picker=None,
        cloner=FakeCloner(),
    )
    return bot, deps


def text_update(text):
    return {
        "message": {
            "message_id": 10,
            "date": MSG_TS,
            "from": {"id": USER, "first_name": "Vini"},
            "chat": {"id": USER},
            "text": text,
        },
    }


def callback_update(data):
    return {
        "callback_query": {
            "id": "cb1",
            "from": {"id": USER, "first_name": "Vini"},
            "message": {"message_id": 20, "chat": {"id": USER}},
            "data": data,
        }
    }


async def test_confirmar_compra_que_cruza_o_ano_pede_aprovacao():
    bot, deps = make_bot()
    await bot.handle_update(text_update("geladeira 3000 em 6x"))
    pid = next(iter(bot.store.items))

    await bot.handle_update(callback_update(f"confirm:{pid}"))

    texto = deps["telegram"].edits[-1]["text"]
    assert texto == M.MSG_PARCELAS_OUTRO_ANO.format(ano=2027, ano_atual=2026)
    teclado = deps["telegram"].edits[-1]["reply_markup"]
    assert teclado["inline_keyboard"][0][0]["callback_data"] == f"prox:{pid}"
    assert pid in bot.store.items


async def test_aprovar_cria_a_planilha_e_grava_em_cada_ano():
    bot, deps = make_bot()
    await bot.handle_update(text_update("geladeira 3000 em 6x"))
    pid = next(iter(bot.store.items))
    await bot.handle_update(callback_update(f"confirm:{pid}"))

    await bot.handle_update(callback_update(f"prox:{pid}"))

    sheets = bot.sheets
    assert len(sheets.parcelas) == 1
    _, parcelas_2026, total = sheets.parcelas[0]
    assert total == 6 and len(parcelas_2026) == 1
    assert bot.cloner.garantidos == [(USER, 2027)]
    assert bot.cloner.gravados == [("sheet-2027", 2027, 5)]
    assert not bot.store.items
    assert "2027" in deps["telegram"].edits[-1]["text"]
    assert "sheet-2027" in deps["telegram"].edits[-1]["text"]


async def test_criar_planilha_no_modelo_anual_cria_a_do_ano_seguinte():
    bot, deps = make_bot()
    await bot.handle_update(text_update("/criar_planilha"))

    assert bot.cloner.garantidos == [(USER, 2027)]
    assert deps["telegram"].sent[-1]["text"] == M.MSG_CRIAR_PLANILHA_ANO.format(
        ano=2027, url="https://docs.google.com/spreadsheets/d/sheet-2027/edit"
    )
