"""Testes unitários da revisão da T32: lock por chat, memória best effort e modo dono."""

import asyncio
import html
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app import messages as M
from app.bot import BotService
from app.memory import Context
from app.queries import ReadError
from app.router import Intencao, Rota

NOW = datetime(2026, 10, 9, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
MSG_TS = 1791504000
OWNER = 111


class FakeTelegram:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text})
        return {"message_id": 99}


class FakeRouter:
    def __init__(self, intencao=Intencao.OUTRO):
        self.intencao = intencao

    async def route(self, texto):
        return Rota(self.intencao, 0.9, origem="jev")


class FakeMemory:
    def __init__(self):
        self.records = []
        self.resets = []
        self.purges = 0
        outer = self

        class Store:
            def purge_expired(self):
                outer.purges += 1
                return 0

        self.store = Store()

    def context(self, chat_id):
        return Context(summary=None, recent=tuple(self.records))

    async def record(self, chat_id, role, text):
        self.records.append((role, text))

    def reset(self, chat_id):
        self.resets.append(chat_id)
        return True


class BrokenMemory:
    """Memória que falha em todas as operações (deve ser best effort)."""

    def __init__(self):
        outer = self

        class Store:
            def purge_expired(self):
                raise RuntimeError("store quebrado")

        self.store = Store()
        self.records = []
        self._outer = outer

    def context(self, chat_id):
        raise RuntimeError("contexto quebrado")

    async def record(self, chat_id, role, text):
        self.records.append((role, text))
        raise RuntimeError("gravação quebrada")

    def reset(self, chat_id):
        raise RuntimeError("reset quebrado")


class FakeChatAgent:
    def __init__(self, answer="resposta", exc=None, usar_loader=False):
        self.calls = []
        self.answer_text = answer
        self.exc = exc
        self.usar_loader = usar_loader
        self.ativas = 0
        self.max_ativas = 0
        self.eventos = []
        self.atraso = 0.0

    async def answer(self, pergunta, agora, context, registros_loader):
        self.calls.append(pergunta)
        self.ativas += 1
        self.max_ativas = max(self.max_ativas, self.ativas)
        self.eventos.append(("inicio", pergunta))
        try:
            if self.atraso:
                await asyncio.sleep(self.atraso)
            if self.exc:
                raise self.exc
            if self.usar_loader:
                await registros_loader()
            return self.answer_text
        finally:
            self.eventos.append(("fim", pergunta))
            self.ativas -= 1


class FakeSheets:
    async def registros(self, t_id):
        return []

    async def append_pagamento(self, *a):
        return True

    def forget(self, t_id):
        pass


class FakeRecovery:
    def __init__(self):
        self.avisos = []

    async def avisar(self, chat_id):
        self.avisos.append(chat_id)

    async def handle_callback(self, *a):
        pass


def make_bot(
    chat_agent=None,
    memory=None,
    read_agent=None,
    sheets=None,
    allowed_user_ids=None,
):
    bot = BotService(
        telegram=FakeTelegram(),
        transcriber=None,
        router=FakeRouter(),
        extractor=None,
        read_agent=read_agent,
        store=None,
        writer=None,
        allowed_user_ids=allowed_user_ids or {OWNER},
        timezone="America/Sao_Paulo",
        clock=lambda: NOW,
        sheets=sheets,
        recovery=FakeRecovery(),
        connect=None,
        memory=memory or FakeMemory(),
        chat_agent=chat_agent or FakeChatAgent(),
    )
    return bot, bot.telegram


def text_update(text, chat_id=OWNER, user_id=OWNER, message_id=10):
    return {
        "update_id": message_id,
        "message": {
            "message_id": message_id,
            "date": MSG_TS,
            "from": {"id": user_id, "first_name": "Vini"},
            "chat": {"id": chat_id},
            "text": text,
        },
    }


# --- lock por chat -------------------------------------------------------------------------------


async def test_duas_mensagens_do_mesmo_chat_nao_intercalam():
    agente = FakeChatAgent(answer="ok")
    agente.atraso = 0.01
    memoria = FakeMemory()
    bot, telegram = make_bot(chat_agent=agente, memory=memoria)

    await asyncio.gather(
        bot.handle_update(text_update("primeira", message_id=1)),
        bot.handle_update(text_update("segunda", message_id=2)),
    )

    assert agente.max_ativas == 1
    assert agente.eventos == [
        ("inicio", "primeira"),
        ("fim", "primeira"),
        ("inicio", "segunda"),
        ("fim", "segunda"),
    ]
    assert memoria.records == [
        ("user", "primeira"),
        ("assistant", "ok"),
        ("user", "segunda"),
        ("assistant", "ok"),
    ]
    assert [m["text"] for m in telegram.sent] == ["ok", "ok"]
    assert bot._chat_locks == {}


async def test_locks_sao_por_chat_e_liberados_ao_terminar():
    agente = FakeChatAgent(answer="ok")
    agente.atraso = 0.01
    outro = 222
    bot, _ = make_bot(chat_agent=agente, allowed_user_ids={OWNER, outro})

    await asyncio.gather(
        bot.handle_update(text_update("a", chat_id=OWNER, user_id=OWNER, message_id=1)),
        bot.handle_update(text_update("b", chat_id=outro, user_id=outro, message_id=2)),
    )

    assert agente.max_ativas == 2
    assert bot._chat_locks == {}


# --- memória best effort -------------------------------------------------------------------------


async def test_memoria_falhando_nao_quebra_a_resposta():
    agente = FakeChatAgent(answer="Você gastou R$ 10,00.")
    memoria = BrokenMemory()
    bot, telegram = make_bot(chat_agent=agente, memory=memoria)

    await bot.handle_update(text_update("quanto gastei?"))

    assert telegram.sent[-1]["text"] == "Você gastou R$ 10,00."
    # A falha da memória não impede a tentativa de gravar os turnos.
    assert memoria.records == [
        ("user", "quanto gastei?"),
        ("assistant", "Você gastou R$ 10,00."),
    ]


async def test_reset_falhando_ainda_responde_nova_conversa():
    bot, telegram = make_bot(memory=BrokenMemory())
    await bot.handle_update(text_update("/novo"))
    assert telegram.sent[-1]["text"] == M.MSG_NOVA_CONVERSA


async def test_memoria_guarda_o_texto_sem_escape():
    escapada = html.escape("<b>R$ 10</b> & pronto")
    agente = FakeChatAgent(answer=escapada)
    memoria = FakeMemory()
    bot, telegram = make_bot(chat_agent=agente, memory=memoria)

    await bot.handle_update(text_update("resume"))

    assert telegram.sent[-1]["text"] == escapada
    assert memoria.records[-1] == ("assistant", "<b>R$ 10</b> & pronto")


async def test_comando_novo_nao_entra_na_memoria_nem_chama_o_agente():
    agente = FakeChatAgent()
    memoria = FakeMemory()
    bot, telegram = make_bot(chat_agent=agente, memory=memoria)

    await bot.handle_update(text_update("/novo"))

    assert memoria.resets == [OWNER]
    assert memoria.records == []
    assert agente.calls == []
    assert telegram.sent[-1]["text"] == M.MSG_NOVA_CONVERSA


# --- modo dono: loader e erros -------------------------------------------------------------------


class RepoQuebrado:
    def registros(self):
        raise RuntimeError("planilha fora do ar")


async def test_modo_dono_converte_erro_do_repo_em_read_error():
    bot, _ = make_bot(read_agent=SimpleNamespace(repo=RepoQuebrado()))
    with pytest.raises(ReadError):
        await bot._registros_dono()


async def test_modo_dono_erro_do_repo_vira_mensagem_de_falha():
    agente = FakeChatAgent(answer="nunca chega aqui", usar_loader=True)
    bot, telegram = make_bot(chat_agent=agente, read_agent=SimpleNamespace(repo=RepoQuebrado()))

    await bot.handle_update(text_update("quanto gastei?"))

    assert telegram.sent[-1]["text"] == M.MSG_LEITURA_FAILED


async def test_modo_dono_sem_repo_vira_read_error():
    bot, _ = make_bot(read_agent=SimpleNamespace(repo=None))
    with pytest.raises(ReadError):
        await bot._registros_dono()
