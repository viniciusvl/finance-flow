"""Aceite da T32: agente conversacional. Spec: specs/tasks/T32-agente-conversacional.md"""

import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app import messages as M
from app.queries import Registro
from app.router import Intencao, Rota
from app.user_sheets import SheetMissing

pytestmark = pytest.mark.task("T32")

NOW = datetime(2026, 10, 9, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
MSG_TS = 1791504000
OWNER = 111

REGISTROS = [
    Registro(date(2026, 9, 3), Decimal("50"), categoria="saúde", descricao="Farmácia Pague Menos"),
    Registro(date(2026, 10, 1), Decimal("420"), categoria="mercado", descricao="Assaí"),
    Registro(
        date(2026, 10, 5),
        Decimal("32.9"),
        categoria="transporte",
        metodo_pagamento="cartao_credito",
        descricao="Uber",
    ),
]


# --- LLM falso: roteiro de respostas -------------------------------------------------------------


def _call(cid, name, args):
    fn = type("F", (), {"name": name, "arguments": json.dumps(args)})()
    return type("TC", (), {"id": cid, "type": "function", "function": fn})()


def tool_step(*calls):
    return {"tool_calls": [_call(f"c{i}", n, a) for i, (n, a) in enumerate(calls)], "content": None}


def text_step(content):
    return {"tool_calls": None, "content": content}


class ScriptLLM:
    def __init__(self, steps=(), exc=None):
        self.steps, self.exc, self.requests = list(steps), exc, []
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
                outer.last_kwargs = kw
                if outer.exc:
                    raise outer.exc
                step = outer.steps.pop(0) if outer.steps else text_step("ok")
                msg = type("M", (), dict(step, role="assistant"))()
                choice = type("C", (), {"message": msg, "finish_reason": "stop"})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": Completions()})()


class Loader:
    def __init__(self, registros=REGISTROS, exc=None):
        self.registros, self.exc, self.calls = registros, exc, 0

    async def __call__(self):
        self.calls += 1
        if self.exc:
            raise self.exc
        return list(self.registros)


def empty_context():
    from app.memory import Context

    return Context(summary=None, recent=())


def agent(llm, **kw):
    from app.chat_agent import ChatAgent

    return ChatAgent(api_key="k", client=llm, **kw)


def _is_tool(m):
    return isinstance(m, dict) and m.get("role") == "tool"


def tool_results(llm):
    """Conteúdo JSON das mensagens `tool` enviadas na última chamada."""
    return [json.loads(m["content"]) for m in llm.requests[-1] if _is_tool(m)]


# --- ChatAgent -----------------------------------------------------------------------------------


def test_tools_definidas():
    from app.chat_agent import TOOLS

    nomes = {t["function"]["name"] for t in TOOLS}
    # T34 acrescenta ferramentas de cálculo; todas continuam só de leitura.
    assert not any(
        verbo in nome for nome in nomes for verbo in ("registr", "grav", "salv", "apag", "edit")
    )
    assert nomes >= {
        "total_periodo",
        "total_por_categoria",
        "total_por_metodo",
        "ultimos_gastos",
        "parcelas_futuras",
        "buscar_gastos",
    }


async def test_resposta_direta_sem_ferramenta_nao_le_planilha():
    llm = ScriptLLM([text_step("Oi! Posso te ajudar com seus gastos.")])
    loader = Loader()
    out = await agent(llm).answer("oi", NOW, empty_context(), loader)
    assert out == "Oi! Posso te ajudar com seus gastos."
    assert loader.calls == 0
    system = llm.requests[0][0]
    assert system["role"] == "system" and "2026-10-09" in system["content"]
    assert llm.requests[0][-1] == {"role": "user", "content": "oi"}
    assert llm.last_kwargs["tool_choice"] == "auto"


async def test_contexto_entra_antes_da_pergunta():
    from app.conversation import Summary, Turn
    from app.memory import Context

    ctx = Context(
        summary=Summary(periodo_em_foco="setembro/2026"),
        recent=(
            Turn(1, OWNER, "user", "quanto gastei em setembro?", 0.0),
            Turn(2, OWNER, "assistant", "R$ 50,00", 0.0),
        ),
    )
    llm = ScriptLLM([text_step("certo")])
    await agent(llm).answer("e em outubro?", NOW, ctx, Loader())
    msgs = llm.requests[0]
    assert "setembro/2026" in msgs[1]["content"] and msgs[1]["role"] == "system"
    assert msgs[2] == {"role": "user", "content": "quanto gastei em setembro?"}
    assert msgs[3] == {"role": "assistant", "content": "R$ 50,00"}
    assert msgs[4] == {"role": "user", "content": "e em outubro?"}


async def test_ferramenta_total_periodo_e_loader_uma_vez():
    llm = ScriptLLM(
        [
            tool_step(
                ("total_periodo", {"inicio": "2026-10-01", "fim": "2026-10-31"}),
                ("total_periodo", {"inicio": "2026-09-01", "fim": "2026-09-30"}),
            ),
            text_step("Outubro: R$ 452,90; setembro: R$ 50,00."),
        ]
    )
    loader = Loader()
    out = await agent(llm).answer("compare out e set", NOW, empty_context(), loader)
    assert out == "Outubro: R$ 452,90; setembro: R$ 50,00."
    assert loader.calls == 1
    resultados = json.dumps(tool_results(llm), ensure_ascii=False)
    assert "R$ 452,90" in resultados and "R$ 50,00" in resultados
    ids = [m.get("tool_call_id") for m in llm.requests[-1] if _is_tool(m)]
    assert ids == ["c0", "c1"]


async def test_buscar_gastos_sem_acento_e_caixa():
    llm = ScriptLLM([tool_step(("buscar_gastos", {"texto": "FARMACIA"})), text_step("achei")])
    await agent(llm).answer("farmácia?", NOW, empty_context(), Loader())
    resultado = json.dumps(tool_results(llm), ensure_ascii=False)
    assert "Farmácia Pague Menos" in resultado and "Assaí" not in resultado


async def test_ultimos_gastos_campos():
    llm = ScriptLLM([tool_step(("ultimos_gastos", {"n": 1})), text_step("Uber")])
    await agent(llm).answer("último?", NOW, empty_context(), Loader())
    resultado = json.dumps(tool_results(llm), ensure_ascii=False)
    for campo in ("2026-10-05", "Uber", "transporte", "cartao_credito", "R$ 32,90"):
        assert campo in resultado


@pytest.mark.parametrize(
    "call",
    [
        ("total_periodo", {"inicio": "ontem", "fim": "2026-10-31"}),
        ("ultimos_gastos", {"n": 500}),
        ("apagar_tudo", {}),
    ],
)
async def test_argumento_invalido_vira_erro_para_o_modelo(call):
    llm = ScriptLLM([tool_step(call), text_step("desculpe")])
    out = await agent(llm).answer("x", NOW, empty_context(), Loader())
    assert out == "desculpe"
    assert "erro" in tool_results(llm)[0]


async def test_resposta_escapada_e_vazia():
    # Sem números: desde a T34, número sem ferramenta é barrado pelo number_guard.
    llm = ScriptLLM([text_step("<b>pronto</b> & ok")])
    out = await agent(llm).answer("x", NOW, empty_context(), Loader())
    assert out == "&lt;b&gt;pronto&lt;/b&gt; &amp; ok"
    out = await agent(ScriptLLM([text_step("")])).answer("x", NOW, empty_context(), Loader())
    assert out == M.MSG_LEITURA_NAO_SUPORTADA


async def test_estouro_de_passos():
    passos = [tool_step(("parcelas_futuras", {}))] * 10
    out = await agent(ScriptLLM(passos), max_steps=3).answer("x", NOW, empty_context(), Loader())
    assert out == M.MSG_CHAT_FALHOU


async def test_erro_do_llm_vira_chat_error():
    from app.chat_agent import ChatError

    with pytest.raises(ChatError):
        await agent(ScriptLLM(exc=RuntimeError("down"))).answer("x", NOW, empty_context(), Loader())


async def test_erro_do_loader_propaga():
    llm = ScriptLLM([tool_step(("ultimos_gastos", {"n": 3}))])
    with pytest.raises(SheetMissing):
        await agent(llm).answer("x", NOW, empty_context(), Loader(exc=SheetMissing("x")))


def test_prompt_e_mensagens():
    from app.prompts import CHAT_SYSTEM_PROMPT

    assert CHAT_SYSTEM_PROMPT.strip()
    assert M.MSG_CHAT_FALHOU and M.MSG_NOVA_CONVERSA
    assert "/novo" in M.MSG_HELP


# --- integração no BotService --------------------------------------------------------------------


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text})
        return {"message_id": 99}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append(text)
        return {}

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answers.append(text)
        return True


class FakeRouter:
    def __init__(self, intencao):
        self.intencao = intencao

    async def route(self, texto):
        return Rota(self.intencao, 0.9, origem="jev")


class FakeMemory:
    def __init__(self):
        from app.conversation import ConversationStore  # noqa: F401  (T30 presente)

        self.records, self.resets, self.purges = [], [], 0
        outer = self

        class Store:
            def purge_expired(self):
                outer.purges += 1
                return 0

        self.store = Store()

    def context(self, chat_id):
        from app.memory import Context

        return Context(summary=None, recent=tuple(self.records))

    async def record(self, chat_id, role, text):
        self.records.append((role, text))

    def reset(self, chat_id):
        self.resets.append(chat_id)
        return True


class FakeChatAgent:
    def __init__(self, answer="Você gastou R$ 452,90.", exc=None):
        self.calls, self.answer_text, self.exc = [], answer, exc

    async def answer(self, pergunta, agora, context, registros_loader):
        self.calls.append({"pergunta": pergunta, "context": context})
        if self.exc:
            raise self.exc
        self.loaded = await registros_loader()
        return self.answer_text


class FakeSheets:
    def __init__(self):
        self.reads = []

    async def registros(self, t_id):
        self.reads.append(t_id)
        return REGISTROS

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


def make_bot(intencao=Intencao.OUTRO, chat_agent=None, clock=lambda: NOW):
    from app.bot import BotService

    deps = dict(
        telegram=FakeTelegram(),
        memory=FakeMemory(),
        chat_agent=chat_agent or FakeChatAgent(),
        sheets=FakeSheets(),
        recovery=FakeRecovery(),
    )
    bot = BotService(
        deps["telegram"],
        None,
        FakeRouter(intencao),
        None,
        None,
        None,
        None,
        allowed_user_ids={OWNER},
        timezone="America/Sao_Paulo",
        clock=clock,
        sheets=deps["sheets"],
        recovery=deps["recovery"],
        connect=None,
        memory=deps["memory"],
        chat_agent=deps["chat_agent"],
    )
    return bot, deps


def text_update(text):
    return {
        "update_id": 1,
        "message": {
            "message_id": 10,
            "date": MSG_TS,
            "from": {"id": OWNER, "first_name": "Vini"},
            "chat": {"id": OWNER},
            "text": text,
        },
    }


@pytest.mark.parametrize("intencao", [Intencao.OUTRO, Intencao.LEITURA])
async def test_outro_e_leitura_vao_para_o_chat(intencao):
    bot, deps = make_bot(intencao)
    await bot.handle_update(text_update("e no mês passado?"))
    call = deps["chat_agent"].calls[0]
    assert call["pergunta"] == "e no mês passado?"
    assert call["context"].recent == ()  # contexto lido ANTES de gravar a mensagem atual
    assert deps["chat_agent"].loaded == REGISTROS and deps["sheets"].reads == [OWNER]
    assert deps["telegram"].sent[-1]["text"] == "Você gastou R$ 452,90."
    assert deps["memory"].records == [
        ("user", "e no mês passado?"),
        ("assistant", "Você gastou R$ 452,90."),
    ]


async def test_segunda_mensagem_ve_a_primeira_no_contexto():
    bot, deps = make_bot()
    await bot.handle_update(text_update("quanto gastei em setembro?"))
    await bot.handle_update(text_update("e em outubro?"))
    ctx = deps["chat_agent"].calls[1]["context"]
    assert [r for r in ctx.recent] == [
        ("user", "quanto gastei em setembro?"),
        ("assistant", "Você gastou R$ 452,90."),
    ]


async def test_chat_error_vira_mensagem():
    from app.chat_agent import ChatError

    bot, deps = make_bot(chat_agent=FakeChatAgent(exc=ChatError("x")))
    await bot.handle_update(text_update("oi"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_CHAT_FALHOU
    assert deps["memory"].records[-1] == ("assistant", M.MSG_CHAT_FALHOU)


async def test_planilha_excluida_no_chat():
    bot, deps = make_bot(chat_agent=FakeChatAgent(exc=SheetMissing("x")))
    await bot.handle_update(text_update("quanto gastei?"))
    assert deps["recovery"].avisos == [OWNER]


async def test_comando_novo_limpa_memoria_e_nao_grava():
    bot, deps = make_bot()
    await bot.handle_update(text_update("/novo"))
    assert deps["memory"].resets == [OWNER]
    assert deps["telegram"].sent[-1]["text"] == M.MSG_NOVA_CONVERSA
    assert deps["memory"].records == []
    assert deps["chat_agent"].calls == []


async def test_purge_no_maximo_uma_vez_por_hora():
    agora = [NOW]
    bot, deps = make_bot(clock=lambda: agora[0])
    await bot.handle_update(text_update("a"))
    await bot.handle_update(text_update("b"))
    assert deps["memory"].purges == 1
    agora[0] = NOW.replace(hour=11, minute=1)
    await bot.handle_update(text_update("c"))
    assert deps["memory"].purges == 2


def test_settings_de_memoria():
    from app.config import Settings

    s = Settings(_env_file=None)
    assert s.memory_ttl_seconds == 21600
    assert s.memory_keep_recent == 6
    assert s.memory_compact_after == 12
    assert s.memory_max_context_chars == 6000
    assert s.chat_enabled is True


def test_evals_de_conversa():
    from pathlib import Path

    import yaml

    dados = yaml.safe_load(Path("evals/conversa.yaml").read_text(encoding="utf-8"))
    conversas = dados["conversas"] if isinstance(dados, dict) else dados
    assert len(conversas) >= 8
    for c in conversas:
        assert c["turnos"] and c["espera"]
    assert any("/novo" in t for c in conversas for t in c["turnos"])
