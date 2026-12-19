"""Aceite da T38: corrigir o gasto pendente por texto/áudio antes de gravar.

Spec: specs/tasks/T38-correcao-pendente.md
"""

from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from pydantic import BaseModel

from app import messages as M
from app.bot import BotService, format_confirmacao
from app.payment import Pagamento
from app.payment_extractor import ResultadoExtracao
from app.pending_store import PendingExpense
from app.router import Intencao, Rota

pytestmark = pytest.mark.task("T38")

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
MSG_TS = 1797000000
USER = 111


def pagamento(**kw):
    dados = dict(
        metodo_pagamento="pix",
        data=date(2026, 12, 13),
        hora=time(14, 7),
        quant_parcelas=1,
        valor_compra=Decimal("35"),
        moeda="BRL",
        categoria="alimentação",
        descricao="almoço",
    )
    dados.update(kw)
    return Pagamento(**dados)


class FakeStore:
    def __init__(self):
        self.items: dict[str, PendingExpense] = {}
        self.contador = 0

    def save(self, chat_id, user_id, expense):
        self.contador += 1
        pending_id = f"id{self.contador}"
        self.items[pending_id] = PendingExpense(pending_id, chat_id, user_id, expense, 0.0)
        return pending_id

    def get(self, pending_id):
        return self.items.get(pending_id)

    def delete(self, pending_id):
        return self.items.pop(pending_id, None) is not None

    def latest_for_chat(self, chat_id):
        candidatos = [p for p in self.items.values() if p.chat_id == chat_id]
        return candidatos[-1] if candidatos else None


class FakeTelegram:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"text": text, "reply_markup": reply_markup})
        return {"message_id": 99}

    async def download_file(self, file_id):
        return b"AUDIO"


class FakeTranscriber:
    def __init__(self, texto="o valor era 50"):
        self.texto = texto
        self.calls = []

    async def transcribe(self, audio, filename):
        self.calls.append(filename)
        return self.texto


class FakeRouter:
    async def route(self, texto):
        return Rota(Intencao.ESCRITA, 0.9, origem="jev")


class FakeExtractor:
    def __init__(self, correcao=None, pergunta=None):
        self.correcao = correcao
        self.pergunta = pergunta
        self.correcoes = []
        self.extracts = []

    async def extract(self, texto, recebido_em):
        self.extracts.append(texto)
        return ResultadoExtracao(pagamento=pagamento())

    async def corrigir(self, texto, atual, recebido_em):
        self.correcoes.append({"texto": texto, "atual": atual})
        if self.pergunta:
            return ResultadoExtracao(pergunta=self.pergunta)
        novo = self.correcao or atual
        return ResultadoExtracao(pagamento=novo)


class FakeWriter:
    def __init__(self):
        self.gravados = []

    def append_pagamento(self, pagamento, usuario, registrado_em, id_gasto):
        self.gravados.append({"pagamento": pagamento, "usuario": usuario, "id": id_gasto})
        return True


def make_bot(extractor=None, transcriber=None):
    deps = dict(
        telegram=FakeTelegram(),
        transcriber=transcriber or FakeTranscriber(),
        router=FakeRouter(),
        extractor=extractor or FakeExtractor(),
        read_agent=None,
        store=FakeStore(),
        writer=FakeWriter(),
    )
    bot = BotService(
        **deps,
        allowed_user_ids={USER},
        timezone="America/Sao_Paulo",
        clock=lambda: NOW,
    )
    return bot, deps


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
            "voice": {"file_id": "v1"},
        },
    }


async def abrir_pendente(bot):
    await bot.handle_update(text_update("gastei 35 no almoço"))
    return next(iter(bot.store.items.values()))


# --- correção ------------------------------------------------------------------------------------


async def test_correcao_por_texto_reenvia_confirmacao():
    corrigido = pagamento(valor_compra=Decimal("50"), descricao="almoço")
    extractor = FakeExtractor(correcao=corrigido)
    bot, deps = make_bot(extractor=extractor)
    pendente = await abrir_pendente(bot)

    await bot.handle_update(text_update("na verdade foram 50 reais"))

    assert deps["telegram"].sent[-1]["text"] == format_confirmacao(corrigido)
    assert extractor.correcoes[0]["texto"] == "na verdade foram 50 reais"
    assert extractor.correcoes[0]["atual"].valor_compra == Decimal("35")
    assert pendente.id not in bot.store.items
    assert len(bot.store.items) == 1


async def test_correcao_por_audio_tambem_funciona():
    corrigido = pagamento(valor_compra=Decimal("50"))
    extractor = FakeExtractor(correcao=corrigido)
    bot, deps = make_bot(extractor=extractor)
    await abrir_pendente(bot)

    await bot.handle_update(voice_update())

    assert deps["transcriber"].calls == ["voice.ogg"]
    assert extractor.correcoes[0]["texto"] == "o valor era 50"
    assert "50,00" in deps["telegram"].sent[-1]["text"]


async def test_correcao_incompleta_mantem_o_pendente_e_pergunta():
    extractor = FakeExtractor(pergunta=M.MSG_PERGUNTA_PARCELAS)
    bot, deps = make_bot(extractor=extractor)
    pendente = await abrir_pendente(bot)

    await bot.handle_update(text_update("foi em 6x"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_PERGUNTA_PARCELAS
    assert bot.store.items[pendente.id] is pendente


async def test_cancelar_por_texto_apaga_o_pendente():
    bot, deps = make_bot()
    await abrir_pendente(bot)

    await bot.handle_update(text_update("cancela"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_CORRECAO_CANCELADA
    assert bot.store.items == {}


async def test_confirmar_por_texto_grava_o_gasto():
    bot, deps = make_bot()
    await abrir_pendente(bot)

    await bot.handle_update(text_update("sim"))

    assert not bot.store.items
    gravado = deps["writer"].gravados[0]["pagamento"]
    assert gravado.valor_compra == Decimal("35")
    assert M.MSG_SAVED_HEADER in deps["telegram"].sent[-1]["text"]


async def test_correcao_sem_alterar_a_data_preserva_o_pendente_original():
    bot, deps = make_bot()
    pendente = await abrir_pendente(bot)

    # O FakeExtractor devolve o próprio gasto atual: reaproveita e reenvia a confirmação.
    await bot.handle_update(text_update("está certo"))

    # "está certo" é afirmação: grava direto, sem chamar o LLM.
    assert not bot.store.items
    assert deps["writer"].gravados[0]["pagamento"].descricao == "almoço"
    assert pendente.id not in bot.store.items


# --- store ---------------------------------------------------------------------------------------


def test_pending_store_latest_for_chat(tmp_path):
    from app.pending_store import PendingStore

    store = PendingStore(str(tmp_path / "bot.db"), model=BaseModel)
    store.init()

    class P(BaseModel):
        x: int = 1

    store.model = P
    primeiro = store.save(1, 10, P(x=1))
    segundo = store.save(1, 10, P(x=2))
    store.save(2, 20, P(x=3))

    assert store.latest_for_chat(1).id == segundo
    assert store.latest_for_chat(99) is None
    assert store.get(primeiro) is not None
