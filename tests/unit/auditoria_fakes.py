"""Fakes compartilhados pelos testes da auditoria de bugs (`test_auditoria_*.py`)."""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.bot import BotService
from app.payment import Pagamento
from app.payment_extractor import ResultadoExtracao
from app.pending_store import PendingExpense
from app.router import Intencao, Rota

USER = 111
MSG_TS = 1797000000
TZ = ZoneInfo("America/Sao_Paulo")


def pagamento(**kw):
    dados = dict(
        metodo_pagamento="pix",
        data=date(2026, 12, 13),
        hora=None,
        quant_parcelas=1,
        valor_compra=Decimal("35"),
        moeda="BRL",
        categoria="alimentação",
        descricao="almoço",
    )
    dados.update(kw)
    return Pagamento(**dados)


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
    """Store em memória com `created_at` controlado pelo relógio do teste."""

    def __init__(self, clock=lambda: 0.0):
        self.items = {}
        self.contador = 0
        self.clock = clock
        self.purgas = 0

    def save(self, chat_id, user_id, expense):
        self.contador += 1
        pid = f"id{self.contador}"
        self.items[pid] = PendingExpense(pid, chat_id, user_id, expense, self.clock())
        return pid

    def get(self, pid):
        return self.items.get(pid)

    def delete(self, pid):
        return self.items.pop(pid, None) is not None

    def latest_for_chat(self, chat_id):
        itens = [p for p in self.items.values() if p.chat_id == chat_id]
        return max(itens, key=lambda p: p.created_at) if itens else None

    def recent_for_chat(self, chat_id, max_age_seconds):
        pendente = self.latest_for_chat(chat_id)
        if pendente is None or self.clock() - pendente.created_at > max_age_seconds:
            return None
        return pendente

    def purge_expired(self):
        self.purgas += 1
        return 0


class FakeRouter:
    def __init__(self, intencao=Intencao.ESCRITA):
        self.intencao = intencao
        self.textos = []

    async def route(self, texto):
        self.textos.append(texto)
        return Rota(self.intencao, 0.9, origem="jev")


class FakeExtractor:
    def __init__(self, resultado=None, correcao=None):
        self.resultado = resultado
        self.correcao = correcao
        self.extraidos, self.corrigidos = [], []

    async def extract(self, texto, recebido_em):
        self.extraidos.append(texto)
        return self.resultado or ResultadoExtracao(pagamento=pagamento(descricao=texto))

    async def corrigir(self, texto, atual, recebido_em):
        self.corrigidos.append(texto)
        return self.correcao or ResultadoExtracao(pagamento=atual)


def make_bot(*, now=None, store=None, **kwargs):
    now = now or datetime(2026, 12, 13, 10, 0, tzinfo=TZ)
    deps = dict(
        telegram=FakeTelegram(),
        transcriber=None,
        router=FakeRouter(),
        extractor=FakeExtractor(),
        read_agent=None,
        store=store if store is not None else FakeStore(),
        writer=None,
    )
    for chave in list(deps):
        if chave in kwargs:
            deps[chave] = kwargs.pop(chave)
    bot = BotService(
        **deps,
        allowed_user_ids={USER},
        timezone="America/Sao_Paulo",
        clock=lambda: now,
        **kwargs,
    )
    return bot, deps


def text_update(text, ts=MSG_TS):
    return {
        "message": {
            "message_id": 10,
            "date": ts,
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
