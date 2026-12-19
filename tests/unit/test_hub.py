"""Hub Finanças ↔ Calendário (calendar-flow): modo por pessoa, repasse e prefixo."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from app.hub import (
    HUB_SECRET_HEADER,
    MODO_CALENDARIO,
    MODO_FINANCAS,
    HubRouter,
    ModoStore,
)
from app.messages import MSG_CALENDARIO_INDISPONIVEL
from app.telegram_api import TelegramClient

URL = "https://exemplo.test/calendar-flow/hub/update"
SEGREDO = "segredo-do-hub"
PESSOA = 111
OUTRA = 222


class FakeTelegram:
    def __init__(self) -> None:
        self.enviadas: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> dict:
        self.enviadas.append((chat_id, text))
        return {}


class FakeFinancas:
    def __init__(self) -> None:
        self.updates: list[dict[str, Any]] = []
        self.telegram = FakeTelegram()

    async def handle_update(self, update: dict[str, Any]) -> None:
        self.updates.append(update)


def _msg(texto: str, t_id: int = PESSOA) -> dict[str, Any]:
    return {
        "update_id": 1,
        "message": {"message_id": 5, "from": {"id": t_id}, "chat": {"id": t_id}, "text": texto},
    }


def _callback(data: str, t_id: int = PESSOA) -> dict[str, Any]:
    return {
        "update_id": 2,
        "callback_query": {
            "id": "cb",
            "from": {"id": t_id},
            "data": data,
            "message": {"message_id": 9, "chat": {"id": t_id}},
        },
    }


@pytest.fixture
def modos(tmp_path) -> ModoStore:
    store = ModoStore(str(tmp_path / "bot.db"))
    store.init()
    return store


def _hub(
    modos: ModoStore, url: str = URL, segredo: str = SEGREDO
) -> tuple[HubRouter, FakeFinancas]:
    financas = FakeFinancas()
    return HubRouter(financas, modos, url, segredo, permitidos=[PESSOA]), financas


def test_modo_padrao_e_financas(modos):
    assert modos.get(PESSOA) == MODO_FINANCAS


async def test_mensagem_no_modo_padrao_vai_para_financas(modos):
    hub, financas = _hub(modos)
    with respx.mock(assert_all_called=False) as mock:
        rota = mock.post(URL)
        await hub.handle_update(_msg("gastei 30 no almoço"))
    assert not rota.called
    assert financas.updates == [_msg("gastei 30 no almoço")]


@pytest.mark.parametrize("comando", ["/calendario", "/agendamentos", "/bot_calendario@MeuBot"])
async def test_comando_calendario_muda_o_modo_e_repassa(modos, comando):
    hub, financas = _hub(modos)
    with respx.mock as mock:
        rota = mock.post(URL).respond(200, json={"ok": True})
        await hub.handle_update(_msg(comando))
    assert modos.get(PESSOA) == MODO_CALENDARIO
    assert financas.updates == []
    pedido = rota.calls.last.request
    assert pedido.headers[HUB_SECRET_HEADER] == SEGREDO
    assert json.loads(pedido.content) == _msg(comando)


async def test_no_modo_calendario_tudo_vai_para_o_calendar_flow(modos):
    hub, financas = _hub(modos)
    modos.set(PESSOA, MODO_CALENDARIO)
    with respx.mock as mock:
        rota = mock.post(URL).respond(200, json={"ok": True})
        await hub.handle_update(_msg("segunda tenho aula de 10 às 12"))
    assert rota.call_count == 1
    assert financas.updates == []


async def test_callback_cal_vai_para_o_calendario_em_qualquer_modo(modos):
    hub, financas = _hub(modos)
    with respx.mock as mock:
        rota = mock.post(URL).respond(200, json={"ok": True})
        await hub.handle_update(_callback("cal:confirm:abc"))
    assert rota.call_count == 1
    assert financas.updates == []


async def test_callback_de_financas_fica_em_financas_mesmo_no_modo_calendario(modos):
    hub, financas = _hub(modos)
    modos.set(PESSOA, MODO_CALENDARIO)
    with respx.mock(assert_all_called=False) as mock:
        rota = mock.post(URL)
        await hub.handle_update(_callback("confirm:abc"))
    assert not rota.called
    assert financas.updates == [_callback("confirm:abc")]


@pytest.mark.parametrize("comando", ["/financas", "/bot_financas"])
async def test_comando_financas_volta_e_mostra_a_ajuda(modos, comando):
    hub, financas = _hub(modos)
    modos.set(PESSOA, MODO_CALENDARIO)
    await hub.handle_update(_msg(comando))
    assert modos.get(PESSOA) == MODO_FINANCAS
    assert financas.updates[-1]["message"]["text"] == "/help"


async def test_calendario_nao_configurado_avisa_e_fica_em_financas(modos):
    hub, financas = _hub(modos, url="", segredo="")
    await hub.handle_update(_msg("/calendario"))
    assert modos.get(PESSOA) == MODO_FINANCAS
    assert financas.telegram.enviadas == [(PESSOA, MSG_CALENDARIO_INDISPONIVEL)]


async def test_calendar_flow_fora_do_ar_avisa(modos):
    hub, financas = _hub(modos)
    modos.set(PESSOA, MODO_CALENDARIO)
    with respx.mock as mock:
        mock.post(URL).mock(side_effect=httpx.ConnectError("caiu"))
        await hub.handle_update(_msg("o que tenho amanhã?"))
    assert financas.telegram.enviadas == [(PESSOA, MSG_CALENDARIO_INDISPONIVEL)]


async def test_calendar_flow_recusando_avisa(modos):
    hub, financas = _hub(modos)
    modos.set(PESSOA, MODO_CALENDARIO)
    with respx.mock as mock:
        mock.post(URL).respond(401)
        await hub.handle_update(_msg("o que tenho amanhã?"))
    assert financas.telegram.enviadas == [(PESSOA, MSG_CALENDARIO_INDISPONIVEL)]


async def test_nao_autorizado_nunca_vai_para_o_calendario(modos):
    hub, financas = _hub(modos)
    with respx.mock(assert_all_called=False) as mock:
        rota = mock.post(URL)
        await hub.handle_update(_msg("/calendario", t_id=OUTRA))
    assert not rota.called
    assert modos.get(OUTRA) == MODO_FINANCAS
    assert financas.updates == [_msg("/calendario", t_id=OUTRA)]


def test_modo_persiste_entre_instancias(tmp_path):
    caminho = str(tmp_path / "bot.db")
    primeira = ModoStore(caminho)
    primeira.init()
    primeira.set(PESSOA, MODO_CALENDARIO)
    segunda = ModoStore(caminho)
    segunda.init()
    assert segunda.get(PESSOA) == MODO_CALENDARIO


def test_hub_expoe_o_telegram_de_financas(modos):
    hub, financas = _hub(modos)
    assert hub.telegram is financas.telegram


async def test_prefixo_em_send_e_edit():
    prefixo = "💰 <b>Finanças</b>\n"
    with respx.mock as mock:
        envio = mock.post("https://api.telegram.org/botT/sendMessage").respond(
            200, json={"ok": True, "result": {}}
        )
        edicao = mock.post("https://api.telegram.org/botT/editMessageText").respond(
            200, json={"ok": True, "result": {}}
        )
        async with httpx.AsyncClient() as http:
            cliente = TelegramClient("T", http=http, prefixo=prefixo)
            await cliente.send_message(1, "oi")
            await cliente.edit_message_text(1, 2, "editado")
    assert json.loads(envio.calls.last.request.content)["text"] == prefixo + "oi"
    assert json.loads(edicao.calls.last.request.content)["text"] == prefixo + "editado"


def test_settings_tem_prefixo_de_financas_por_padrao():
    from app.config import Settings

    assert Settings.model_fields["mensagem_prefixo"].default == "💰 <b>Finanças</b>\n"
