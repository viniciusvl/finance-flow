"""Auditoria #13: states de OAuth e sessões de setup vencidos são apagados (1x por hora)."""

from datetime import datetime, timedelta

from tests.unit.auditoria_fakes import TZ, FakeStore, make_bot, text_update


class StoreExpiravel:
    def __init__(self):
        self.purgas = 0

    def purge_expired(self):
        self.purgas += 1
        return 0


class StoreQuebrado:
    def purge_expired(self):
        raise RuntimeError("banco fora")


async def test_purga_stores_expiraveis_no_maximo_uma_vez_por_hora():
    agora = [datetime(2026, 12, 13, 10, 0, tzinfo=TZ)]
    states, sessions, pendentes = StoreExpiravel(), StoreExpiravel(), FakeStore()
    bot, _ = make_bot(store=pendentes, expiraveis=(states, sessions, StoreQuebrado()))
    bot.clock = lambda: agora[0]

    await bot.handle_update(text_update("almoço 35"))
    await bot.handle_update(text_update("/start"))
    assert (states.purgas, sessions.purgas, pendentes.purgas) == (1, 1, 1)

    agora[0] += timedelta(hours=1, minutes=1)
    await bot.handle_update(text_update("/start"))
    assert (states.purgas, sessions.purgas, pendentes.purgas) == (2, 2, 2)
