"""Aceite da T36: planilha no modelo anual (meses, gastos fixos e variáveis).

Spec: specs/tasks/T36-modelo-anual-de-planilha.md
"""

from datetime import date, datetime
from decimal import Decimal

import pytest

from app import messages as M
from app.bot import BotService
from app.onboarding import comandos_do_bot
from app.payment import Pagamento
from app.router import Intencao, Rota
from app.sheet_schema import SheetSchema
from app.template_anual import ABAS
from app.user_sheets import LayoutNaoSuportado, UserSheets

pytestmark = pytest.mark.task("T36")

SCHEMA = SheetSchema.from_dict(
    {
        "aba": "Gastos",
        "colunas": [
            {"nome": "Data", "campo": "data", "tipo": "data"},
            {"nome": "Descrição", "campo": "descricao", "tipo": "texto"},
            {"nome": "Valor", "campo": "valor_compra", "tipo": "moeda"},
            {"nome": "ID", "campo": "id", "tipo": "texto"},
        ],
    }
)
CABECALHO = ["Categoria", "Descrição", "Data", "Parcela", "Pagamento", "Valor"]


class FakeWorksheet:
    def __init__(self, titulo, linha_cabecalho=30):
        self.title = titulo
        self.grid = [["" for _ in range(7)] for _ in range(105)]
        if linha_cabecalho == 30:
            self.grid[29] = list(CABECALHO)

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


class FakeSpreadsheet:
    def __init__(self, abas):
        self.abas = abas

    def worksheets(self):
        return list(self.abas.values())

    def worksheet(self, titulo):
        if titulo not in self.abas:
            raise KeyError(titulo)
        return self.abas[titulo]


class FakeGoogle:
    def __init__(self, spreadsheet):
        self.spreadsheet = spreadsheet
        self.tokens = []

    def client(self, token):
        self.tokens.append(token)
        planilha = self.spreadsheet

        class Client:
            def open_by_key(self, sheet_id):
                return planilha

        return Client()


class FakeCredentials:
    async def access_token(self, t_id):
        return "token-1"


class FakeRepo:
    def get_sheet(self, t_id):
        return "sheet-1"


class FakeTelegram:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append(text)
        return {}


class FakeSheetsComErro:
    async def registros(self, t_id):
        raise LayoutNaoSuportado("formato")

    async def append_pagamento(self, *args, **kwargs):
        raise LayoutNaoSuportado("formato")

    def forget(self, t_id):
        pass


class FakeRouter:
    async def route(self, texto):
        return Rota(Intencao.LEITURA, 0.9, origem="jev")


class FakeReadAgent:
    async def answer(self, pergunta, agora, registros=None):
        return "ok"


def pagamento(**kw):
    dados = dict(
        metodo_pagamento="pix",
        data=date(2026, 1, 15),
        quant_parcelas=1,
        valor_compra=Decimal("35"),
        moeda="BRL",
        categoria="alimentação",
        descricao="almoço",
    )
    dados.update(kw)
    return Pagamento(**dados)


def planilha_anual():
    return FakeSpreadsheet({aba: FakeWorksheet(aba) for aba in ABAS.values()})


# --- adapter anual -------------------------------------------------------------------------------


async def test_user_sheets_grava_e_le_no_modelo_anual():
    spread = planilha_anual()
    google = FakeGoogle(spread)
    sheets = UserSheets(FakeCredentials(), FakeRepo(), SCHEMA, client_factory=google.client)

    assert await sheets.append_pagamento(
        1,
        pagamento(
            metodo_pagamento="credito_parcelado",
            quant_parcelas=2,
            valor_compra=Decimal("100"),
            categoria="mercado",
            descricao="geladeira",
            data=date(2026, 1, 10),
        ),
        "Vini",
        datetime(2026, 1, 10),
        "id-1",
    )

    assert spread.abas["Jan"].grid[30][:6] == [
        "Mercado",
        "geladeira",
        "2026-01-10",
        2,
        "Cartão 1",
        50.0,
    ]
    assert spread.abas["Fev"].grid[30][:6] == [
        "Mercado",
        "geladeira",
        "2026-02-10",
        2,
        "Cartão 1",
        50.0,
    ]

    registros = await sheets.registros(1)
    assert [r.descricao for r in registros] == ["geladeira", "geladeira"]
    assert registros[0].categoria == "mercado"
    assert registros[0].metodo_pagamento == "credito_a_vista"


async def test_user_sheets_rejeita_formato_desconhecido():
    spread = FakeSpreadsheet({"Outra": FakeWorksheet("Outra", linha_cabecalho=None)})
    sheets = UserSheets(
        FakeCredentials(), FakeRepo(), SCHEMA, client_factory=FakeGoogle(spread).client
    )
    with pytest.raises(LayoutNaoSuportado):
        await sheets.registros(1)


# --- bot -----------------------------------------------------------------------------------------


def make_bot(sheets):
    return BotService(
        telegram=FakeTelegram(),
        transcriber=None,
        router=FakeRouter(),
        extractor=None,
        read_agent=FakeReadAgent(),
        store=None,
        writer=None,
        allowed_user_ids={1},
        sheets=sheets,
    )


async def test_bot_avisa_quando_formato_nao_suportado():
    bot = make_bot(FakeSheetsComErro())
    update = {
        "message": {
            "message_id": 1,
            "date": 1797000000,
            "from": {"id": 1},
            "chat": {"id": 1},
            "text": "quanto gastei?",
        }
    }
    await bot.handle_update(update)
    assert M.MSG_PLANILHA_FORMATO in bot.telegram.sent


# --- categorias e menu ---------------------------------------------------------------------------


def test_prompt_do_extrator_tem_as_categorias_do_modelo():
    from app.prompts import PAYMENT_EXTRACTION_SYSTEM_PROMPT

    for categoria in ("mercado", "moradia", "assinaturas", "lanches/cafes", "contas pessoais"):
        assert categoria in PAYMENT_EXTRACTION_SYSTEM_PROMPT


def test_menu_continua_valido():
    comandos = comandos_do_bot(multiusuario=True)
    assert {c["command"] for c in comandos} >= {"conectar_google", "criar_planilha", "help"}
    for comando in comandos:
        assert comando["command"].replace("_", "").isalnum()
