"""Testes unitários do modelo anual de planilha (T36)."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from app.payment import Pagamento
from app.sheet_schema import SheetSchema
from app.template_anual import (
    ABAS,
    CARTAO_PADRAO,
    LAYOUT_ANUAL,
    LAYOUT_DESCONHECIDO,
    LAYOUT_FLAT,
    TemplateAnualRepository,
    TemplateAnualWriter,
    adicionar_meses,
    detectar_layout,
)

SCHEMA = SheetSchema.from_dict(
    {
        "aba": "Gastos",
        "colunas": [
            {"nome": "Data", "campo": "data", "tipo": "data"},
            {"nome": "Descrição", "campo": "descricao", "tipo": "texto"},
            {"nome": "Valor", "campo": "valor_compra", "tipo": "moeda"},
            {"nome": "ID", "campo": "id", "tipo": "texto"},
        ],
    }
)


class FakeWorksheet:
    """Aba falsa com as colunas K..Q (7 colunas) e as linhas 1..105."""

    def __init__(self, title, header=None, header_row=30):
        self.title = title
        self.grid = [["" for _ in range(7)] for _ in range(105)]
        if header is not None:
            for i, valor in enumerate(header):
                self.grid[header_row - 1][i] = valor
        self.updates = []

    def row_values(self, row):
        valores = self.grid[row - 1]
        return [""] * 10 + list(valores)

    def get(self, range_name, **kwargs):
        inicio, fim = range_name.split(":")[0][1:], range_name.split(":")[1][1:]
        primeira, ultima = int(inicio), int(fim)
        return [list(self.grid[i - 1]) for i in range(primeira, ultima + 1)]

    def update(self, range_name, values, value_input_option=None):
        linha = int(range_name.split(":")[0][1:])
        self.grid[linha - 1] = list(values[0])
        self.updates.append((range_name, values, value_input_option))
        return {}


class FakeSpreadsheet:
    def __init__(self, abas):
        self.abas = abas

    def worksheets(self):
        return list(self.abas.values())

    def worksheet(self, title):
        if title not in self.abas:
            raise KeyError(title)
        return self.abas[title]


def planilha_anual():
    header = ["Categoria", "Descrição", "Data", "Parcela", "Pagamento", "Valor"]
    return FakeSpreadsheet({aba: FakeWorksheet(aba, header=header) for aba in ABAS.values()})


def pagamento(**kw):
    dados = dict(
        metodo_pagamento="pix",
        data=date(2026, 1, 15),
        quant_parcelas=1,
        valor_compra=Decimal("35"),
        moeda="BRL",
        categoria="alimentação",
        descricao="almoço",
    )
    dados.update(kw)
    return Pagamento(**dados)


@pytest.mark.parametrize(
    "base,meses,esperado",
    [
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2024, 1, 31), 1, date(2024, 2, 29)),
        (date(2026, 11, 30), 3, date(2027, 2, 28)),
        (date(2026, 12, 15), 1, date(2027, 1, 15)),
    ],
)
def test_adicionar_meses_limita_o_dia(base, meses, esperado):
    assert adicionar_meses(base, meses) == esperado


def test_detectar_layout_anual():
    assert detectar_layout(planilha_anual(), SCHEMA) == LAYOUT_ANUAL


def test_detectar_layout_flat():
    aba = FakeWorksheet("Gastos")
    aba.grid[0] = ["", ""]  # placeholder; header real na linha 1
    planilha = FakeSpreadsheet({"Gastos": aba})
    aba.row_values = lambda row: SCHEMA.header()
    assert detectar_layout(planilha, SCHEMA) == LAYOUT_FLAT


def test_detectar_layout_desconhecido():
    planilha = FakeSpreadsheet({"Outra": FakeWorksheet("Outra")})
    assert detectar_layout(planilha, SCHEMA) == LAYOUT_DESCONHECIDO


def test_writer_grava_uma_linha_por_parcela():
    planilha = planilha_anual()
    writer = TemplateAnualWriter(planilha)

    assert writer.append_pagamento(
        pagamento(
            metodo_pagamento="credito_parcelado",
            quant_parcelas=6,
            valor_compra=Decimal("3000"),
            categoria="compras gerais",
            descricao="geladeira",
            data=date(2026, 1, 31),
        ),
        "Vini",
        datetime(2026, 1, 31, 10, 0),
        "id-1",
    )

    esperado = [
        ("Jan", date(2026, 1, 31)),
        ("Fev", date(2026, 2, 28)),
        ("Mar", date(2026, 3, 31)),
        ("Abr", date(2026, 4, 30)),
        ("Mai", date(2026, 5, 31)),
        ("Jun", date(2026, 6, 30)),
    ]
    for aba, data_parcela in esperado:
        linha = planilha.abas[aba].grid[30]  # primeira linha de dados (31)
        assert linha == [
            "Compras gerais",
            "geladeira",
            data_parcela.isoformat(),
            6,
            CARTAO_PADRAO,
            500.0,
        ]
    # A parcela vai para o mês seguinte, não para o mesmo mês.
    assert planilha.abas["Jul"].grid[30] == [""] * 7


def test_writer_nao_duplica_no_duplo_clique():
    planilha = planilha_anual()
    writer = TemplateAnualWriter(planilha)
    p = pagamento(valor_compra=Decimal("100"), descricao="mercado", categoria="mercado")

    assert writer.append_pagamento(p, "Vini", datetime(2026, 1, 15), "id-1") is True
    # Duplo clique = o mesmo pendente; outro pendente igual é outro gasto (auditoria #3).
    assert writer.append_pagamento(p, "Vini", datetime(2026, 1, 15), "id-1") is False
    preenchidas = [linha for linha in planilha.abas["Jan"].grid if linha[1] == "mercado"]
    assert len(preenchidas) == 1


def test_writer_mapeia_categoria_e_pagamento():
    planilha = planilha_anual()
    writer = TemplateAnualWriter(planilha)
    writer.append_pagamento(
        pagamento(
            metodo_pagamento="debito",
            categoria="uber/transporte",
            descricao="uber",
            data=date(2026, 3, 10),
        ),
        "Vini",
        datetime(2026, 3, 10),
        "id-1",
    )
    linha = planilha.abas["Mar"].grid[30]
    assert linha[0] == "Uber/transporte"
    assert linha[4] == "Débito"
    assert linha[5] == 35.0


def test_reader_le_tabelas_fixa_e_variavel_e_normaliza():
    planilha = planilha_anual()
    jan = planilha.abas["Jan"]
    jan.grid[5] = ["Moradia", "aluguel", datetime(2026, 1, 5), 1, "Boleto", 1500.0, True]
    jan.grid[30] = ["Uber/transporte", "uber", datetime(2026, 1, 6), 1, "Pix", 32.0, False]
    jan.grid[31] = ["", "", None, "", "", 0.0, ""]
    fev = planilha.abas["Fev"]
    fev.grid[30] = ["Compras gerais", "geladeira", datetime(2026, 2, 28), 6, "Cartão 1", 500.0, ""]

    registros = TemplateAnualRepository(planilha).registros()

    por_descricao = {r.descricao: r for r in registros}
    assert por_descricao["aluguel"].categoria == "moradia"
    assert por_descricao["aluguel"].metodo_pagamento == "boleto"
    assert por_descricao["aluguel"].valor_compra == Decimal("1500.00")
    assert por_descricao["uber"].categoria == "transporte"
    assert por_descricao["uber"].metodo_pagamento == "pix"
    assert por_descricao["geladeira"].metodo_pagamento == "credito_a_vista"
    assert por_descricao["geladeira"].quant_parcelas == 1
    assert len(registros) == 3


def test_reader_ignora_linha_sem_descricao():
    planilha = planilha_anual()
    planilha.abas["Jan"].grid[30] = ["Mercado", "", datetime(2026, 1, 6), 1, "Pix", 50.0, ""]
    assert TemplateAnualRepository(planilha).registros() == []
