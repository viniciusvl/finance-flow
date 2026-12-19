"""Auditoria #7: textos do LLM/da planilha são escapados antes de ir no HTML do Telegram."""

from datetime import date
from decimal import Decimal

from app.payment_extractor import ResultadoExtracao
from app.queries import Registro
from app.read_agent import ReadAgent
from tests.unit.auditoria_fakes import FakeExtractor, FakeStore, make_bot, text_update

MOTIVO = "Isso <b>não</b> é gasto & <script>"


async def test_motivo_do_llm_e_escapado_na_resposta_de_nao_gasto():
    extractor = FakeExtractor(resultado=ResultadoExtracao(erro=MOTIVO))
    bot, deps = make_bot(extractor=extractor)

    await bot.handle_update(text_update("bom dia"))

    texto = deps["telegram"].sent[-1]["text"]
    assert "Isso &lt;b&gt;não&lt;/b&gt; é gasto &amp; &lt;script&gt;" in texto
    assert "<script>" not in texto


async def test_motivo_do_llm_e_escapado_na_correcao():
    store = FakeStore()
    extractor = FakeExtractor(correcao=ResultadoExtracao(erro=MOTIVO))
    bot, deps = make_bot(extractor=extractor, store=store)
    await bot.handle_update(text_update("almoço 35 no pix"))

    await bot.handle_update(text_update("muda isso aí"))

    texto = deps["telegram"].sent[-1]["text"]
    assert "&lt;script&gt;" in texto
    assert "<script>" not in texto


def test_leitura_escapa_descricao_e_categoria_da_planilha():
    agente = ReadAgent(api_key="k", repo=None, client=object())
    registros = [
        Registro(date(2026, 10, 1), Decimal("10"), categoria="<i>x</i>", descricao="a<b>c"),
    ]

    ultimos = agente._responder("ultimos_gastos", {"n": 5}, registros, date(2026, 10, 2))
    grupos = agente._responder(
        "total_por_categoria",
        {"inicio": "2026-10-01", "fim": "2026-10-31"},
        registros,
        date(2026, 10, 2),
    )

    assert "a&lt;b&gt;c" in ultimos and "<b>" not in ultimos
    assert "&lt;i&gt;x&lt;/i&gt;" in grupos and "<i>" not in grupos
