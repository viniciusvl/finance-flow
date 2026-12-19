"""Auditoria #5: um gasto pendente antigo não "engole" as mensagens novas."""

from app.payment import Pagamento
from app.pending_store import PendingStore
from app.router import Intencao
from tests.unit.auditoria_fakes import (
    FakeExtractor,
    FakeRouter,
    FakeStore,
    make_bot,
    pagamento,
    text_update,
)


class FakeReadAgent:
    def __init__(self):
        self.perguntas = []

    async def answer(self, texto, recebido_em, registros=None):
        self.perguntas.append(texto)
        return "💰 Total: R$ 35,00"


def bot_com_pendente(idade_segundos, router=None):
    agora = [1000.0]
    store = FakeStore(clock=lambda: agora[0])
    extractor = FakeExtractor()
    bot, deps = make_bot(
        store=store, extractor=extractor, router=router or FakeRouter(), read_agent=FakeReadAgent()
    )
    antigo = store.save(111, 111, pagamento(descricao="almoço"))
    agora[0] += idade_segundos
    return bot, deps, store, extractor, antigo


async def test_pendente_antigo_nao_vira_correcao_de_gasto_novo():
    bot, _, store, extractor, antigo = bot_com_pendente(11 * 60)

    await bot.handle_update(text_update("gastei 30 no uber"))

    assert extractor.corrigidos == []
    assert extractor.extraidos == ["gastei 30 no uber"]
    assert antigo in store.items  # o gasto antigo continua esperando o botão
    assert len(store.items) == 2


async def test_pendente_recente_continua_aceitando_correcao():
    bot, _, store, extractor, antigo = bot_com_pendente(60)

    await bot.handle_update(text_update("o valor era 50"))

    assert extractor.corrigidos == ["o valor era 50"]
    assert extractor.extraidos == []


async def test_pergunta_com_pendente_recente_vai_para_a_consulta():
    bot, deps, store, extractor, antigo = bot_com_pendente(60, FakeRouter(Intencao.LEITURA))

    await bot.handle_update(text_update("quanto gastei esta semana?"))

    assert extractor.corrigidos == []
    assert deps["read_agent"].perguntas == ["quanto gastei esta semana?"]
    assert deps["router"].textos == ["quanto gastei esta semana?"]  # roteado uma vez só
    assert antigo in store.items


async def test_cancelar_por_texto_nao_chama_o_roteador():
    bot, deps, store, _, _ = bot_com_pendente(60, FakeRouter(Intencao.LEITURA))

    await bot.handle_update(text_update("cancela"))

    assert deps["router"].textos == []
    assert store.items == {}


def test_pending_store_recent_for_chat(tmp_path):
    agora = [1000.0]
    store = PendingStore(str(tmp_path / "p.db"), clock=lambda: agora[0], model=Pagamento)
    store.init()
    pid = store.save(1, 1, pagamento())

    assert store.recent_for_chat(1, 600).id == pid
    agora[0] += 601
    assert store.recent_for_chat(1, 600) is None
    assert store.latest_for_chat(1).id == pid
