"""T42 no bot: pendente de cada tipo, mensagens escapadas, recusas e resumo."""

from datetime import date
from decimal import Decimal

from app import messages as M
from app.bot import format_confirmacao_registro, format_registro_gravado, format_resumo
from app.movimentos import Entrada, Investimento
from app.payment_extractor import ResultadoMovimento
from app.router import Intencao
from app.template_anual import AreaCheia, ResultadoInvestimento, ResumoMes
from app.user_sheets import ModeloAnualNecessario
from tests.unit.auditoria_fakes import (
    USER,
    FakeExtractor,
    FakeRouter,
    callback_update,
    make_bot,
    pagamento,
    text_update,
)


def entrada(**kw):
    dados = dict(valor="5.000,00", descricao="Salário", data=date(2026, 12, 13))
    dados.update(kw)
    return Entrada(**dados)


class Sheets:
    """Planilha anual falsa: guarda o que foi gravado e devolve um resumo fixo."""

    def __init__(self, erro=None, resumo=None):
        self.erro = erro
        self.gravadas = []
        self.resumo_fixo = resumo

    async def layout(self, t_id):
        return "anual"

    async def append_entrada(self, t_id, registro, pid):
        if self.erro:
            raise self.erro
        self.gravadas.append(registro)
        return True

    async def append_pagamento(self, *args):
        self.gravadas.append(args[1])
        return True

    async def resumo(self, t_id, mes):
        return self.resumo_fixo


class Extractor(FakeExtractor):
    def __init__(self, registro):
        super().__init__()
        self.registro = registro
        self.entradas = []

    async def extrair_entrada(self, texto, recebido_em):
        self.entradas.append(texto)
        return ResultadoMovimento(registro=self.registro)


def test_textos_da_ia_sao_escapados_no_html():
    texto = format_confirmacao_registro(entrada(descricao="<b>Pix</b> & cia"))
    assert "&lt;b&gt;Pix&lt;/b&gt; &amp; cia" in texto
    inv = Investimento(valor="1,00", local="<i>x</i>", data=date(2026, 1, 1))
    assert "&lt;i&gt;x&lt;/i&gt;" in format_confirmacao_registro(inv)


def test_registro_gravado_do_investimento_usa_o_resultado_da_gravacao():
    inv = Investimento(
        valor="500,00", local="Tesouro", data=date(2027, 1, 5), valor_anterior="1.000,00"
    )
    resultado = ResultadoInvestimento(
        local="Tesouro",
        valor=Decimal(500),
        anterior=Decimal(1200),
        total=Decimal(1700),
        novo=False,
    )
    texto = format_registro_gravado(inv, resultado)
    assert texto.startswith(M.MSG_INVESTIMENTO_REGISTRADO)
    assert "somando aos R$ 1.200,00 que já estão lá → R$ 1.700,00" in texto
    # Já gravado antes (toque repetido): usa a prévia.
    assert "R$ 1.500,00" in format_registro_gravado(inv, None)


def test_resumo_sem_ano_no_titulo():
    resumo = ResumoMes(3, None, Decimal(1), Decimal(2), Decimal(0), Decimal(-1), Decimal(0))
    texto = format_resumo(resumo)
    assert "📊 Resumo de Março" in texto
    assert "• Saldo atual: R$ -1,00" in texto
    assert "📈 Total investido no ano: R$ 0,00" in texto


async def test_entrada_pendente_com_mensagem_outro_pede_os_botoes():
    bot, deps = make_bot(
        router=FakeRouter(Intencao.ENTRADA), extractor=Extractor(entrada()), sheets=Sheets()
    )
    await bot.handle_update(text_update("recebi 5.000 de salário"))
    assert deps["store"].latest_for_chat(USER) is not None
    deps["router"].intencao = Intencao.OUTRO
    await bot.handle_update(text_update("o valor era 6 mil"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_CORRECAO_REGISTRO
    assert deps["extractor"].corrigidos == []  # a correção por LLM é só do gasto


async def test_gasto_pendente_e_uma_entrada_nova_segue_o_fluxo_normal():
    extractor = Extractor(entrada())
    bot, deps = make_bot(router=FakeRouter(Intencao.ESCRITA), extractor=extractor, sheets=Sheets())
    await bot.handle_update(text_update("almoço 35"))
    deps["router"].intencao = Intencao.ENTRADA
    await bot.handle_update(text_update("recebi 5.000 de salário"))
    assert extractor.corrigidos == []
    assert extractor.entradas == ["recebi 5.000 de salário"]
    assert len(deps["store"].items) == 2  # o gasto continua pendente


async def test_confirmar_entrada_recusada_pela_planilha_apaga_o_pendente():
    sheets = Sheets(erro=AreaCheia("entradas", 12))
    bot, deps = make_bot(
        router=FakeRouter(Intencao.ENTRADA), extractor=Extractor(entrada()), sheets=sheets
    )
    await bot.handle_update(text_update("recebi 5.000 de salário"))
    await bot.handle_update(callback_update("confirm:id1"))
    assert "Fontes de renda" in deps["telegram"].edits[-1]["text"]
    assert deps["telegram"].answers[-1] == M.MSG_CALLBACK_NAO_GRAVADO
    assert deps["store"].items == {}


async def test_planilha_trocada_para_o_layout_simples_antes_de_confirmar():
    sheets = Sheets(erro=ModeloAnualNecessario("flat"))
    bot, deps = make_bot(
        router=FakeRouter(Intencao.ENTRADA), extractor=Extractor(entrada()), sheets=sheets
    )
    await bot.handle_update(text_update("recebi 5.000 de salário"))
    await bot.handle_update(text_update("sim"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_PRECISA_MODELO
    assert deps["store"].items == {}


async def test_gasto_com_valor_fora_do_padrao_mostra_o_aviso_sem_escapar():
    extractor = FakeExtractor()
    from app.payment_extractor import ResultadoExtracao

    extractor.resultado = ResultadoExtracao(erro=M.MSG_VALOR_NAO_INSERIDO)
    bot, deps = make_bot(extractor=extractor)
    await bot.handle_update(text_update("aluguel 1.5 mil"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_VALOR_NAO_INSERIDO


async def test_gasto_confirmado_mostra_o_resumo_quando_a_planilha_tem():
    resumo = ResumoMes(12, 2026, Decimal(100), Decimal(35), Decimal(0), Decimal(65), Decimal(0))
    sheets = Sheets(resumo=resumo)
    bot, deps = make_bot(sheets=sheets)
    await bot.handle_update(text_update("almoço 35"))
    await bot.handle_update(callback_update("confirm:id1"))
    texto = deps["telegram"].edits[-1]["text"]
    assert "📊 Resumo de Dezembro" in texto and "• Saldo atual: R$ 65,00" in texto
    assert sheets.gravadas == [pagamento(descricao="almoço 35")]
