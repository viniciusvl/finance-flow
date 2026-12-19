"""Auditoria #10: o aviso de erro chega mesmo se o callback já tiver sido respondido."""

from app import messages as M
from tests.unit.auditoria_fakes import FakeTelegram, callback_update, make_bot


class TelegramCallbackJaRespondido(FakeTelegram):
    async def answer_callback_query(self, callback_query_id, text=None):
        raise RuntimeError("query is too old and response timeout expired")


class StoreQuebrado:
    def get(self, pid):
        raise RuntimeError("banco fora")


async def test_aviso_de_erro_sai_mesmo_com_callback_ja_respondido():
    telegram = TelegramCallbackJaRespondido()
    bot, _ = make_bot(telegram=telegram, store=StoreQuebrado())

    await bot.handle_update(callback_update("confirm:id1"))

    assert telegram.sent == [{"text": M.MSG_ERRO_INESPERADO, "reply_markup": None}]
