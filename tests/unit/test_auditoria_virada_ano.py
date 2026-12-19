"""Auditoria #1 e #2: virada de ano (planilha principal) e gasto de ano anterior."""

from datetime import date, datetime
from decimal import Decimal

from app import messages as M
from app.payment_extractor import ResultadoExtracao
from app.template_anual import ParcelasOutroAno, dividir_parcelas
from tests.unit.auditoria_fakes import (
    TZ,
    USER,
    FakeExtractor,
    FakeStore,
    callback_update,
    make_bot,
    pagamento,
    text_update,
)


class FakeSheets:
    def __init__(self, ano=2026):
        self.ano_atual = ano
        self.parcelas = []
        self.esquecidos = []

    async def ano(self, t_id):
        return self.ano_atual

    async def append_pagamento(self, t_id, pag, *args):
        por_ano = dividir_parcelas(pag)
        if any(a != self.ano_atual for a in por_ano):
            raise ParcelasOutroAno(self.ano_atual, por_ano)
        return True

    async def append_parcelas(self, t_id, pag, parcelas, total):
        self.parcelas.append(parcelas)
        return True

    def forget(self, t_id):
        self.esquecidos.append(t_id)


class FakeCloner:
    def __init__(self):
        self.garantidos, self.gravados = [], []

    async def garantir_para_ano(self, t_id, ano):
        self.garantidos.append(ano)
        return f"sheet-{ano}", f"https://docs.google.com/spreadsheets/d/sheet-{ano}/edit"

    async def gravar_parcelas(self, t_id, sheet_id, ano, pag, parcelas, total):
        self.gravados.append((sheet_id, len(parcelas)))
        return True


class FakeUsers:
    def __init__(self):
        self.sheet = "sheet-2026"
        self.trocas = []

    def get_tokens(self, t_id):
        return object()

    def get_sheet(self, t_id):
        return self.sheet

    def set_sheet(self, t_id, sheet_id):
        self.trocas.append(sheet_id)
        self.sheet = sheet_id


def montar(now, gasto):
    extractor = FakeExtractor(resultado=ResultadoExtracao(pagamento=gasto))
    bot, deps = make_bot(
        now=now,
        store=FakeStore(),
        extractor=extractor,
        sheets=FakeSheets(),
        cloner=FakeCloner(),
        users=FakeUsers(),
    )
    return bot, deps


JANEIRO_2027 = datetime(2027, 1, 5, 10, 0, tzinfo=TZ)
DEZEMBRO_2026 = datetime(2026, 12, 13, 10, 0, tzinfo=TZ)


# --- #1 -----------------------------------------------------------------------------------------


async def test_planilha_do_ano_novo_vira_a_principal_quando_o_ano_ja_virou():
    bot, deps = montar(JANEIRO_2027, pagamento(data=date(2027, 1, 5)))
    await bot.handle_update(text_update("almoço 35"))
    pid = next(iter(bot.store.items))
    await bot.handle_update(callback_update(f"confirm:{pid}"))

    await bot.handle_update(callback_update(f"prox:{pid}"))

    assert bot.cloner.gravados == [("sheet-2027", 1)]
    assert bot.users.trocas == ["sheet-2027"]
    assert bot.sheets.esquecidos == [USER]
    assert M.MSG_PLANILHA_PRINCIPAL_ANO.format(ano=2027) in deps["telegram"].edits[-1]["text"]


async def test_planilha_do_ano_seguinte_nao_vira_principal_antes_da_virada():
    bot, _ = montar(
        DEZEMBRO_2026,
        pagamento(
            metodo_pagamento="credito_parcelado",
            quant_parcelas=3,
            valor_compra=Decimal("300"),
        ),
    )
    await bot.handle_update(text_update("tv 300 em 3x"))
    pid = next(iter(bot.store.items))
    await bot.handle_update(callback_update(f"confirm:{pid}"))

    await bot.handle_update(callback_update(f"prox:{pid}"))

    assert bot.cloner.gravados == [("sheet-2027", 2)]
    assert bot.users.trocas == []
    assert bot.users.sheet == "sheet-2026"


async def test_criar_planilha_em_janeiro_troca_a_principal():
    bot, deps = montar(JANEIRO_2027, pagamento())

    await bot.handle_update(text_update("/criar_planilha"))

    assert bot.cloner.garantidos == [2027]
    assert bot.users.trocas == ["sheet-2027"]
    assert M.MSG_PLANILHA_PRINCIPAL_ANO.format(ano=2027) in deps["telegram"].sent[-1]["text"]


# --- #2 -----------------------------------------------------------------------------------------


async def test_gasto_de_ano_anterior_confirmado_no_botao_explica_e_mantem_o_pendente():
    bot, deps = montar(DEZEMBRO_2026, pagamento(data=date(2025, 12, 20)))
    await bot.handle_update(text_update("almoço 35 dia 20/12/2025"))
    pid = next(iter(bot.store.items))

    await bot.handle_update(callback_update(f"confirm:{pid}"))

    esperado = M.MSG_DATA_OUTRO_ANO.format(ano=2025, ano_atual=2026)
    assert deps["telegram"].sent[-1]["text"] == esperado
    assert deps["telegram"].answers[-1] == M.MSG_CALLBACK_DATA_OUTRO_ANO
    assert all("None" not in (a or "") for a in deps["telegram"].answers)
    assert pid in bot.store.items


async def test_gasto_de_ano_anterior_confirmado_por_texto_tambem_responde():
    bot, deps = montar(DEZEMBRO_2026, pagamento(data=date(2025, 12, 20)))
    await bot.handle_update(text_update("almoço 35 dia 20/12/2025"))
    pid = next(iter(bot.store.items))

    await bot.handle_update(text_update("sim"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_DATA_OUTRO_ANO.format(
        ano=2025, ano_atual=2026
    )
    assert pid in bot.store.items


async def test_aprovar_ano_com_parcela_de_ano_anterior_nao_cria_planilha():
    bot, deps = montar(DEZEMBRO_2026, pagamento(data=date(2025, 12, 20)))
    await bot.handle_update(text_update("almoço 35 dia 20/12/2025"))
    pid = next(iter(bot.store.items))

    await bot.handle_update(callback_update(f"prox:{pid}"))

    assert bot.cloner.garantidos == []
    assert bot.sheets.parcelas == []
    assert deps["telegram"].answers[-1] == M.MSG_CALLBACK_DATA_OUTRO_ANO
    assert pid in bot.store.items


def test_parcelas_outro_ano_separa_anos_anteriores_e_futuros():
    exc = ParcelasOutroAno(2026, {2025: [], 2027: []})
    assert exc.anos_anteriores == [2025]
    assert exc.anos_futuros == [2027]
